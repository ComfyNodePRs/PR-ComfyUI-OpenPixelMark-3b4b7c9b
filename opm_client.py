"""OpenPixelMark delegated PNG signer. Run this file with login, status or logout."""

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import ssl
import stat
import sys
import tempfile
import time
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

_HOST = "openpixelmark.com"
_ORIGIN = "https://" + _HOST
_RESOURCE = _ORIGIN + "/mcp"
_SCOPE = "creator:sign"
_MAX_FILE = 12 * 1024 * 1024
_MAX_JSON = 32 * 1024
_PROOF = 96
_TOKEN_ENV = "OPENPIXELMARK_TOKEN"
_LOGIN = "Run python opm_client.py login as the user running ComfyUI."
_REJECT = "OpenPixelMark rejected the file or authorization. Check your account and image."
_BAD_REPLY = "OpenPixelMark returned an unexpected response. No signed copy was accepted."


class OpenPixelMarkError(RuntimeError):
    """Only fixed, safe diagnostics should reach workflow errors."""


def _require(condition, message=_BAD_REPLY):
    if not condition:
        raise OpenPixelMarkError(message)


def _token(value):
    _require(isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value), _LOGIN)
    return value


def _request(path, *, token=None, body=None, media=None, png=False):
    # A dedicated HTTPS connection never follows redirects or forwards credentials.
    headers = {"Accept": "image/png" if png else "application/json", "Cache-Control": "no-store"}
    if token is not None:
        headers["Authorization"] = "Bearer " + _token(token)
    if media:
        headers["Content-Type"] = media
    conn = http.client.HTTPSConnection(_HOST, timeout=45, context=ssl.create_default_context())
    conn.set_debuglevel(0)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        res = conn.getresponse()
        if res.status in (401, 403):
            raise OpenPixelMarkError("OpenPixelMark authorization is missing or expired. " + _LOGIN)
        if res.status == 429:
            raise OpenPixelMarkError("OpenPixelMark rate limit reached. Wait before retrying.")
        _require(res.status in (200, 201), _REJECT)
        _require(res.headers.get_content_type() == headers["Accept"])
        limit = len(body) + _PROOF if png else _MAX_JSON
        data = res.read(limit + 1)
        _require(len(data) <= limit)
        if png:
            return data, res.getheader("X-OpenPixelMark-Key-Id")
        info = json.loads(data)
        _require(isinstance(info, dict))
        return info
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise OpenPixelMarkError("OpenPixelMark connection or response failed.") from None
    finally:
        conn.close()


def _profile(token):
    info = _request("/api/v1/creator", token=token)
    for name, length in (("keyId", 32), ("agentKeyId", 32), ("agentPublicKey", 64)):
        value = info.get(name)
        _require(isinstance(value, str) and len(value) == length and re.fullmatch("[0-9a-f]+", value))
    handle = info.get("handle")
    _require(isinstance(handle, str) and re.fullmatch("[a-z][a-z0-9_]{2,23}", handle))
    _require(type(info.get("expiresAt")) is int and time.time() * 1000 < info["expiresAt"] < 10**13, _LOGIN)
    return {k: info[k] for k in ("handle", "keyId", "agentKeyId", "agentPublicKey", "expiresAt")}


def _windows_data(data, protect):
    # DPAPI defaults to the current Windows user. Never store plaintext on Windows.
    import ctypes as ct
    from ctypes import wintypes

    class Blob(ct.Structure):
        _fields_ = [("size", wintypes.DWORD), ("ptr", ct.c_void_p)]

    buffer = ct.create_string_buffer(data)
    source = Blob(len(data), ct.addressof(buffer))
    dest = Blob()
    api = ct.windll.crypt32
    fn = api.CryptProtectData if protect else api.CryptUnprotectData
    _require(fn(ct.byref(source), None, None, None, None, 1, ct.byref(dest)),
             "Windows could not secure or open the OpenPixelMark session.")
    try:
        return ct.string_at(dest.ptr, dest.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(dest.ptr))


def _windows_owner_only(path):
    # Protect the new file from inherited ACLs, including on Python < 3.13.
    import ctypes as ct
    from ctypes import wintypes

    api = ct.windll.advapi32
    descriptor = ct.c_void_p()
    failure = "Windows could not protect the OpenPixelMark session file."
    _require(api.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:P(A;;FA;;;OW)", 1, ct.byref(descriptor), None), failure)
    try:
        acl = ct.c_void_p()
        present, defaulted = wintypes.BOOL(), wintypes.BOOL()
        _require(api.GetSecurityDescriptorDacl(descriptor, ct.byref(present), ct.byref(acl),
                                               ct.byref(defaulted)) and present.value and acl.value, failure)
        # SE_FILE_OBJECT, PROTECTED_DACL_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION
        flags = wintypes.DWORD(0x80000004)
        _require(api.SetNamedSecurityInfoW(str(path), 1, flags, None, None, acl, None) == 0, failure)
    finally:
        ct.windll.kernel32.LocalFree(descriptor)


def _session_path():
    directory = Path.home() / ".openpixelmark"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
             "Use a private OpenPixelMark session directory.")
    if os.name != "nt":
        _require(info.st_uid == os.getuid() and not info.st_mode & 0o077,
                 "Only the current user may access ~/.openpixelmark. Set its permissions to 0700.")
    return directory / "session.json"


def _save(session):
    path = _session_path()
    data = json.dumps(session).encode()
    if os.name == "nt":
        data = _windows_data(data, True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(tmp.name)
    try:
        with tmp:
            tmp.write(data)
        if os.name == "nt":
            _windows_owner_only(name)
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def _session():
    if _TOKEN_ENV in os.environ:
        return _token(os.environ[_TOKEN_ENV]), None
    try:
        path = _session_path()
        info = path.lstat()
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= _MAX_JSON, _LOGIN)
        if os.name != "nt":
            _require(info.st_uid == os.getuid() and not info.st_mode & 0o077, _LOGIN)
        data = path.read_bytes()
        if os.name == "nt":
            data = _windows_data(data, False)
        session = json.loads(data)
        _require(isinstance(session, dict) and isinstance(session.get("profile"), dict), _LOGIN)
        return _token(session.get("token")), session["profile"]
    except (OSError, ValueError, RecursionError):
        raise OpenPixelMarkError(_LOGIN) from None


def _active():
    token, pinned = _session()
    if pinned is not None:
        _require(type(pinned.get("expiresAt")) is int and pinned["expiresAt"] > time.time() * 1000, _LOGIN)
    current = _profile(token)
    if pinned is not None:
        _require(all(current[k] == pinned.get(k) for k in current if k != "expiresAt"),
                 "The authorized OpenPixelMark identity changed. " + _LOGIN)
        current["expiresAt"] = min(current["expiresAt"], pinned["expiresAt"])
    return token, current


def _insert_position(png):
    error = "Use an unsigned still PNG with room for a 96-byte proof in the 12 MiB limit."
    _require(isinstance(png, bytes) and len(png) <= _MAX_FILE - _PROOF
             and png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"), error)
    at, insert = 8, None
    while at + 12 <= len(png):
        size = int.from_bytes(png[at:at + 4], "big")
        kind = png[at + 4:at + 8]
        end = at + 8 + size
        _require(end + 4 <= len(png) and kind not in (b"opMS", b"caBX", b"acTL", b"fcTL", b"fdAT"), error)
        _require(zlib.crc32(memoryview(png)[at + 4:end]) == int.from_bytes(png[end:end + 4], "big"), error)
        if kind == b"IDAT" and insert is None:
            insert = at
        if kind == b"IEND":
            _require(size == 0 and end + 4 == len(png) and insert is not None, error)
            return insert
        at = end + 4
    raise OpenPixelMarkError(error)


def sign_png(png: bytes) -> bytes:
    """Sign only as the local authorized account and verify the exact returned bytes."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        raise OpenPixelMarkError("Install cryptography in the ComfyUI Python environment.") from None
    at = _insert_position(png)
    token, profile = _active()
    signed, key_id = _request("/api/v1/sign", token=token, body=png, media="image/png", png=True)
    _require(key_id == profile["agentKeyId"] and len(signed) == len(png) + _PROOF)
    _require(signed[:at] == png[:at] and signed[at + _PROOF:] == png[at:])
    proof = signed[at:at + _PROOF]
    raw_id = bytes.fromhex(key_id)
    _require(proof[:28] == b"\x00\x00\x00\x54" + b"opMSOPM\x01" + raw_id)
    _require(zlib.crc32(proof[4:92]) == int.from_bytes(proof[92:], "big"))
    # Hash the signed PNG with exactly the signature and its CRC zeroed.
    digest = hashlib.sha256(signed[:at + 28])
    digest.update(bytes(68))
    digest.update(memoryview(signed)[at + _PROOF:])
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(profile["agentPublicKey"]))
    try:
        key.verify(proof[28:92], b"OpenPixelMark/image-proof/v1\0" + raw_id + digest.digest())
    except InvalidSignature:
        raise OpenPixelMarkError("OpenPixelMark returned an invalid signature.") from None
    return signed


class _Loopback(HTTPServer):
    def handle_error(self, request, client_address):
        # A closed callback socket should not log request details.
        pass


class _Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Default request logs contain the authorization code and state.

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def do_GET(self):
        server = self.server
        try:
            url = urlsplit(self.path)
            fields = parse_qs(url.query, keep_blank_values=True, max_num_fields=8)
            valid = (self.headers.get_all("Host") == [f"127.0.0.1:{server.server_port}"]
                     and url.path == "/callback" and not url.netloc and not url.scheme
                     and len(fields.get("state", [])) == 1
                     and secrets.compare_digest(fields["state"][0], server.state)
                     and fields.get("iss", [_ORIGIN]) == [_ORIGIN])
        except (ValueError, TypeError):
            valid = False
        if valid:
            codes = fields.get("code", [])
            server.code = codes[0] if len(codes) == 1 and "error" not in fields else ""
        self.send_response(200 if valid else 400)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(b"Return to the OpenPixelMark terminal." if valid else b"Invalid callback.")


def login():
    _require(_TOKEN_ENV not in os.environ, "Unset OPENPIXELMARK_TOKEN before browser login.")
    print("Any workflow or process running as this user can upload and sign images as you during the grant. "
          "Use only on a trusted, private ComfyUI installation.", flush=True)
    _session_path()
    with _Loopback(("127.0.0.1", 0), _Callback) as server:
        server.state, server.code = secrets.token_urlsafe(32), None
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        registration = _request("/oauth/register", media="application/json", body=json.dumps({
            "client_name": "OpenPixelMark for ComfyUI", "redirect_uris": [redirect],
            "token_endpoint_auth_method": "none", "grant_types": ["authorization_code"],
            "response_types": ["code"], "scope": _SCOPE,
        }).encode())
        client = registration.get("client_id")
        _require(isinstance(client, str) and re.fullmatch(r"[!-~]{1,512}", client))
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        params = {"client_id": client, "redirect_uri": redirect, "resource": _RESOURCE}
        query = urlencode({**params, "response_type": "code", "scope": _SCOPE, "state": server.state,
                           "code_challenge_method": "S256", "code_challenge": challenge})
        _require(webbrowser.open(_ORIGIN + "/oauth/authorize?" + query),
                 "Browser login requires a browser on this computer.")
        deadline = time.monotonic() + 180
        server.timeout = 0.5
        while server.code is None and time.monotonic() < deadline:
            server.handle_request()
        _require(server.code, "OpenPixelMark authorization was denied or timed out.")
        code = server.code
    issued = time.time()
    reply = _request("/oauth/token", media="application/x-www-form-urlencoded", body=urlencode({
        **params, "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
    }).encode())
    ttl = reply.get("expires_in")
    _require(str(reply.get("token_type")).lower() == "bearer" and reply.get("scope", _SCOPE) == _SCOPE
             and reply.get("resource", _RESOURCE) == _RESOURCE and type(ttl) is int and 0 < ttl <= 3600)
    token = _token(reply.get("access_token"))
    try:
        profile = _profile(token)
        profile["expiresAt"] = min(profile["expiresAt"], int((issued + ttl) * 1000))
        _save({"token": token, "profile": profile})
    except (OpenPixelMarkError, OSError):
        # The grant already exists. Avoid leaving a usable orphan after a local failure.
        try:
            _request("/api/v1/disconnect", token=token, body=b"")
        except (OpenPixelMarkError, OSError):
            raise OpenPixelMarkError("Login failed. Check connected agents at openpixelmark.com.") from None
        raise
    return profile


def logout():
    env = _TOKEN_ENV in os.environ
    try:
        token, _ = _session()
        _require(_request("/api/v1/disconnect", token=token, body=b"").get("ok") is True)
    except OpenPixelMarkError:
        raise OpenPixelMarkError("Could not confirm disconnection. Check connected agents at openpixelmark.com.") from None
    finally:
        if not env:
            _session_path().unlink(missing_ok=True)


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("login", "status", "logout"):
        print("Usage: python opm_client.py login | status | logout", file=sys.stderr)
        return 2
    try:
        action = sys.argv[1]
        if action == "logout":
            logout()
            print("Signing disconnected." if _TOKEN_ENV not in os.environ else
                  "Environment grant disconnected. Unset OPENPIXELMARK_TOKEN in its parent process.")
        else:
            profile = login() if action == "login" else _active()[1]
            expires = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(profile["expiresAt"] / 1000))
            print(f"Signing as @{profile['handle']} until {expires}.")
        return 0
    except OpenPixelMarkError as error:
        print(str(error), file=sys.stderr)
    except (OSError, webbrowser.Error):
        print("OpenPixelMark could not access the browser or private session.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
