"""Offline CPU test. Run with ComfyUI on PYTHONPATH after installing the codec."""

import asyncio
import hashlib
import json
import shutil
import sys
import tempfile
import time
import zlib
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class LocalServer:
    def send_sync(self, *args, **kwargs):
        pass


class OfflineAgent:
    """Replace only the HTTP boundary. The real client must verify our response."""

    def __init__(self, client):
        self.client = client
        self.private = Ed25519PrivateKey.generate()
        self.key_id = bytes(range(16))
        self.signed = []

    def request(self, path, *, token, body=None, media=None, png=False):
        assert token == "offline-fixture"
        if path == "/api/v1/creator":
            return {
                "handle": "offline_studio",
                "keyId": "b" * 32,
                "agentKeyId": self.key_id.hex(),
                "agentPublicKey": self.private.public_key().public_bytes_raw().hex(),
                "expiresAt": int((time.time() + 600) * 1000),
            }
        assert path == "/api/v1/sign" and media == "image/png" and png
        offset = self.client._insert_position(body)
        prefix = body[:offset] + (84).to_bytes(4, "big")
        carrier = b"opMSOPM\x01" + self.key_id
        suffix = body[offset:]
        digest = hashlib.sha256(prefix + carrier + bytes(68) + suffix).digest()
        proof = self.private.sign(b"OpenPixelMark/image-proof/v1\0" + self.key_id + digest)
        crc = zlib.crc32(carrier + proof).to_bytes(4, "big")
        result = prefix + carrier + proof + crc + suffix
        self.signed.append(result)
        return result, self.key_id.hex()


def run(directory):
    import comfy.cli_args

    comfy.cli_args.args.cpu = True
    comfy.cli_args.args.base_directory = str(directory)
    import comfy.sd  # noqa: F401
    import nodes
    import execution

    # Give the Load Image example a real input without touching the user's workspace.
    (directory / "input").mkdir(exist_ok=True)
    shutil.copyfile(Path(nodes.__file__).parent / "input" / "example.png", directory / "input" / "example.png")
    torch.set_num_threads(2)
    assert asyncio.run(nodes.load_custom_node(str(ROOT)))
    module = nodes.NODE_CLASS_MAPPINGS["OPMCreateSignature"].__module__
    plugin = sys.modules[module.rpartition(".")[0]]
    _, watermark = plugin.opm_codec.load_codec()
    client = plugin.opm_client
    agent = OfflineAgent(client)
    executor = execution.PromptExecutor(LocalServer(), cache_args={"ram": 0, "ram_inactive": 0})
    ids = set()
    # Replace both credentials and transport, even when testing unsigned graphs.
    with patch.object(client, "_session", return_value=("offline-fixture", None)), \
            patch.object(client, "_request", side_effect=agent.request) as calls:
        for index, (example, sign) in enumerate([
            ("watermark-api", False), ("watermark-api", False),
            ("sign-and-save-api", False), ("sign-and-save-api", False),
            ("mark-an-edit-api", False), ("sign-and-save-api", True),
        ]):
            graph = json.loads((ROOT / "api_examples" / f"{example}.json").read_text())
            settings = graph["2"]["inputs"]
            if sign:
                settings.update(sign=True, allow_upload=True)
            ok, error, outputs, invalid = asyncio.run(execution.validate_prompt(str(index), graph, None))
            assert ok and not invalid, (error, invalid)
            result = executor.execute(graph, str(index), execute_outputs=outputs)
            assert result.success, result.status_messages
            item, = result.history_result["outputs"]["3"]["images"]
            path = directory / "output" / item["subfolder"] / item["filename"]
            if sign:
                assert calls.call_count == 2 and agent.signed == [path.read_bytes()]
            else:
                calls.assert_not_called()
            with Image.open(path) as image:
                expected_size = (640, 512) if example == "mark-an-edit-api" else (512, 512)
                assert image.size == expected_size and image.mode == "RGB"
                if example != "watermark-api":
                    assert not image.text
                record = watermark.extract(np.asarray(image), search_crop=False)
            assert record and record["uid"] not in ids
            ids.add(record["uid"])
            for field in ("provider", "system", "version", "model_id", "action", "assistive"):
                assert record[field] == settings[field], field
            print(f"{example} {'offline signature' if sign else 'local'}  {item['filename']}  BP1 {record['uid']}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        run(Path(temp))
