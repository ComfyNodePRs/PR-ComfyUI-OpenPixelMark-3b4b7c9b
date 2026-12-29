"""Offline tests for the OAuth client and exact-byte Ed25519 proof checks."""
import base64
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import opm_client as client


def chunk(kind, data):
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")


IHDR = chunk(b"IHDR", (320).to_bytes(4, "big") * 2 + b"\x08\x02\0\0\0")
PREFIX = b"\x89PNG\r\n\x1a\n" + IHDR + chunk(b"tEXt", b"name\x00test")
DATA = chunk(b"IDAT", zlib.compress(bytes((320 * 3 + 1) * 320))) + chunk(b"IEND", b"")
PNG = PREFIX + DATA
TOKEN = "fixture:user:credential"


def signed_png(private, agent_id, bad=False):
    prefix = b"OPM\x01" + bytes.fromhex(agent_id)
    empty = PREFIX + (84).to_bytes(4, "big") + b"opMS" + prefix + bytes(68) + DATA
    message = b"OpenPixelMark/image-proof/v1\0" + bytes.fromhex(agent_id) + sha256(empty).digest()
    signature = private.sign(message) if not bad else bytes(64)
    return PREFIX + chunk(b"opMS", prefix + signature) + DATA


class Reply:
    def __init__(self, data, status=200, key=None):
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = "image/png" if key else "application/json"
        if key:
            self.headers["X-OpenPixelMark-Key-Id"] = key
        self.data = data if isinstance(data, bytes) else json.dumps(data).encode()

    def read(self, limit):
        return self.data[:limit]

    def getheader(self, key):
        return self.headers.get(key)


class ClientTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for item in (patch.object(Path, "home", return_value=Path(tmp.name)), patch.dict(os.environ, {}),
                     patch.object(http.client, "HTTPSConnection")):
            result = item.start()
            self.addCleanup(item.stop)
        self.https = result
        self.conn = self.https.return_value
        os.environ.pop("OPENPIXELMARK_TOKEN", None)
        self.private = Ed25519PrivateKey.generate()
        self.profile = {"keyId": "a" * 32, "handle": "fixture", "agentKeyId": "b" * 32,
                        "agentPublicKey": self.private.public_key().public_bytes_raw().hex(),
                        "expiresAt": int((time.time() + 3600) * 1000)}
        self.session = Path(tmp.name) / ".openpixelmark" / "session.json"

    def cli(self, command, expected=0):
        output = StringIO()
        with patch.object(client.sys, "argv", ["opm_client.py", command]), redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(client.main(), expected)
        text = output.getvalue()
        for secret in (TOKEN, "fixture-secret", "127.0.0.1", "code_verifier", "code_challenge"):
            self.assertNotIn(secret, text)
        return text

    def test_loopback_login_pkce_status_and_logout(self):
        self.conn.getresponse.side_effect = [
            Reply({"client_id": "fixture"}, 201),
            Reply({"access_token": TOKEN, "expires_in": 3599, "token_type": "bearer", "scope": "creator:sign",
                   "resource": "https://openpixelmark.com/mcp"}),
            Reply(self.profile), Reply(self.profile), Reply({"ok": True}),
        ]
        query, statuses = {}, []

        def browser(url):
            auth = urlsplit(url)
            self.assertEqual((auth.scheme, auth.netloc, auth.path), ("https", "openpixelmark.com", "/oauth/authorize"))
            query.update(parse_qs(auth.query))
            redirect = urlsplit(query["redirect_uri"][0])
            self.assertEqual((redirect.hostname, redirect.path), ("127.0.0.1", "/callback"))

            def callback():
                state = query["state"][0]
                for value, host in (("wrong", redirect.netloc), (state, "other.test"), (state, redirect.netloc)):
                    conn = http.client.HTTPConnection(redirect.hostname, redirect.port, timeout=4)
                    fields = urlencode({"state": value, "code": "fixture-secret", "iss": "https://openpixelmark.com"})
                    conn.request("GET", "/callback?" + fields, headers={"Host": host})
                    res = conn.getresponse()
                    statuses.append(res.status)
                    res.read()
                    conn.close()

            thread = threading.Thread(target=callback)
            thread.start()
            self.addCleanup(thread.join, 5)
            return True

        with patch.object(client.webbrowser, "open", browser):
            login = self.cli("login")
        self.assertIn("Any workflow", login)
        self.assertIn("@fixture", login)
        self.assertEqual(statuses, [400, 400, 200])
        self.assertTrue(self.session.exists())
        if os.name == "nt":
            self.assertNotIn(TOKEN.encode(), self.session.read_bytes())
        else:
            self.assertEqual(self.session.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.session.parent.stat().st_mode & 0o777, 0o700)
        self.assertIn("@fixture", self.cli("status"))
        self.assertIn("disconnected", self.cli("logout"))
        self.assertFalse(self.session.exists())
        for call in self.https.call_args_list:
            self.assertEqual(call.args[0], "openpixelmark.com")
        calls = [c.args for c in self.conn.request.call_args_list]
        self.assertEqual([c[:2] for c in calls], [("POST", "/oauth/register"), ("POST", "/oauth/token"),
                         ("GET", "/api/v1/creator"), ("GET", "/api/v1/creator"), ("POST", "/api/v1/disconnect")])
        self.assertEqual(calls[-1][2], b"")
        registration = json.loads(calls[0][2])
        self.assertEqual(registration["token_endpoint_auth_method"], "none")
        self.assertEqual(registration["redirect_uris"], query["redirect_uri"])
        self.assertEqual(query["scope"], ["creator:sign"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        grant = parse_qs(calls[1][2].decode())
        self.assertEqual(grant["resource"], ["https://openpixelmark.com/mcp"])
        self.assertEqual(grant["resource"], query["resource"])
        self.assertEqual(grant["redirect_uri"], query["redirect_uri"])
        self.assertEqual(grant["code"], ["fixture-secret"])
        hashed = sha256(grant["code_verifier"][0].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(hashed).rstrip(b"=").decode(), query["code_challenge"][0])
        self.assertNotIn("code_verifier", query)

    def test_sign_exact_png_without_reencoding_or_credential_in_body(self):
        os.environ["OPENPIXELMARK_TOKEN"] = TOKEN
        key = self.profile["agentKeyId"]
        signed = signed_png(self.private, key)
        self.conn.getresponse.side_effect = [Reply(self.profile), Reply(signed, key=key)]
        self.assertEqual(client.sign_png(PNG), signed)
        method, path, body, headers = self.conn.request.call_args.args
        self.assertEqual((method, path, body), ("POST", "/api/v1/sign", PNG))
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertFalse(self.session.exists())

    def test_invalid_or_different_proof_and_unrelated_bytes_rejected(self):
        os.environ["OPENPIXELMARK_TOKEN"] = TOKEN
        key = self.profile["agentKeyId"]
        signed = signed_png(self.private, key)
        corrupt = bytearray(signed)
        corrupt[len(PREFIX) + 95] ^= 0x80
        for image, header in [
            (signed, "c" * 32), (signed_png(self.private, "c" * 32), key), (bytes(corrupt), key),
            (signed_png(self.private, key, bad=True), key), (signed + b"x", key),
            (signed_png(Ed25519PrivateKey.generate(), key), key), (signed.replace(b"test", b"fake"), key),
        ]:
            self.conn.getresponse.side_effect = [Reply(self.profile), Reply(image, key=header)]
            with self.assertRaises(client.OpenPixelMarkError):
                client.sign_png(PNG)

    def test_refuse_expired_or_reassigned_grants(self):
        client._save({"token": TOKEN, "profile": dict(self.profile, expiresAt=0)})
        self.cli("status", 1)
        self.https.assert_not_called()
        client._save({"token": TOKEN, "profile": self.profile})
        self.conn.getresponse.return_value = Reply(dict(self.profile, handle="other"))
        with self.assertRaises(client.OpenPixelMarkError):
            client.sign_png(PNG)
        self.assertEqual(self.conn.request.call_count, 1)

    def test_reject_redirects_and_keep_server_errors_private(self):
        os.environ["OPENPIXELMARK_TOKEN"] = TOKEN
        for status in (301, 307, 401, 403, 429, 500):
            reply = Reply({"error": TOKEN}, status)
            reply.headers["Location"] = "https://other.test"
            self.conn.getresponse.return_value = reply
            self.cli("status", 1)
        self.assertEqual(self.conn.request.call_count, 6)
        self.conn.getresponse.side_effect = OSError(TOKEN)
        self.cli("status", 1)

    def test_invalid_png_and_invalid_credentials_blocked_locally(self):
        for png in (b"invalid", PNG + b"x", signed_png(self.private, self.profile["agentKeyId"]),
                    PREFIX + chunk(b"caBX", b"manifest") + DATA, PNG[:-1]):
            with self.assertRaises(client.OpenPixelMarkError):
                client.sign_png(png)
        os.environ["OPENPIXELMARK_TOKEN"] = "agent\r\nheader"
        self.cli("status", 1)
        self.https.assert_not_called()

    def test_failed_disconnect_removes_local_file(self):
        client._save({"token": TOKEN, "profile": self.profile})
        self.conn.getresponse.return_value = Reply({}, 503)
        self.assertIn("Could not confirm", self.cli("logout", 1))
        self.assertFalse(self.session.exists())

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_permissions(self):
        client._save({"token": TOKEN, "profile": self.profile})
        self.session.chmod(0o644)
        self.cli("status", 1)
        self.session.chmod(0o600)
        self.session.parent.chmod(0o755)
        self.cli("status", 1)
        self.https.assert_not_called()
