"""Exercise the ComfyUI node boundary offline with a local IMAGE batch."""

import importlib.util
import io
import json
import math
import os
import sys
import tempfile
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
import torch
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def _load():
    # Load exactly like a custom node package without starting ComfyUI or using
    # any credentials. The stand-ins record calls at the codec and API boundary.
    spec = importlib.util.spec_from_file_location("_opm_fixture", ROOT / "__init__.py")
    package = importlib.util.module_from_spec(spec)
    modules = {
        "_opm_fixture": package,
        "_opm_fixture.opm_client": SimpleNamespace(sign_png=Mock()),
        "_opm_fixture.opm_codec": SimpleNamespace(mark_rgb=Mock()),
        "folder_paths": SimpleNamespace(),
        "comfy.cli_args": SimpleNamespace(args=SimpleNamespace(disable_metadata=False)),
    }
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(package)
    return package.opm_nodes


def _mark(pixels, *labels):
    marked = pixels.copy()
    marked[..., 0] ^= 1
    return marked


def _signed(png):
    # Only a structural fixture. Client tests cover real proof verification.
    start = png.index(b"IDAT") - 4
    chunk = b"opMSOPM\x01" + bytes(80)
    return png[:start] + (84).to_bytes(4, "big") + chunk + zlib.crc32(chunk).to_bytes(4, "big") + png[start:]


def _folder(prefix, directory, width, height):
    # Always suggest the first counter, including when a file already exists.
    prefix = prefix.replace("%width%", str(width)).replace("%height%", str(height))
    subfolder, name = os.path.split(prefix)
    folder = Path(directory, subfolder)
    folder.mkdir(parents=True, exist_ok=True)
    return str(folder), name, 1, subfolder, prefix


class TestNodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nodes = _load()
        cls.ramp = torch.arange(256, dtype=torch.float32).repeat(320 * 320 * 4 // 256).reshape(1, 320, 320, 4) / 255

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.output = Path(self.temp.name)
        self.nodes.folder_paths.get_output_directory = lambda: self.temp.name
        self.nodes.folder_paths.get_save_image_path = _folder
        self.nodes.args.disable_metadata = False
        self.nodes.mark_rgb = Mock(side_effect=_mark)
        self.nodes.sign_png = Mock(side_effect=_signed)
        self.watermark = self.nodes.OPMPixelWatermark()
        self.finalize = self.nodes.OPMCreateSignature().sign_images
        self.save = self.nodes.OPMSaveSignedImage().save_images

    def test_defaults_and_examples(self):
        for file in ("sign-and-save-api.json", "watermark-api.json"):
            graph = json.loads((ROOT / "api_examples" / file).read_text())
            self.assertEqual(graph["1"]["class_type"], "EmptyImage")
            node = self.nodes.NODE_CLASS_MAPPINGS[graph["2"]["class_type"]]
            self.assertTrue(math.isnan(node.IS_CHANGED()))
            fields = node.INPUT_TYPES()["required"]
            self.assertEqual(fields.keys(), graph["2"]["inputs"].keys())
            for name in fields:
                if name != "images":
                    default = fields[name][0][0] if name == "action" else fields[name][1]["default"]
                    self.assertEqual(graph["2"]["inputs"][name], default)
            if node is self.nodes.OPMCreateSignature:
                self.assertEqual(node.RETURN_TYPES, ("OPM_FINAL_PNG",))
                self.assertTrue(fields["watermark"][1]["default"])
                for name in ("sign", "allow_upload", "include_workflow"):
                    self.assertFalse(fields[name][1]["default"])
                self.assertEqual(graph["3"]["class_type"], "OPMSaveSignedImage")
                self.assertEqual(graph["3"]["inputs"]["final_png"], ["2", 0])
            else:
                self.assertEqual(node.RETURN_TYPES, ("IMAGE",))
                self.assertEqual(graph["3"]["class_type"], "SaveImage")

    def test_stock_save_round_trip_preserves_every_byte_and_alpha(self):
        original = self.ramp.clone()
        output, = self.watermark.watermark_images(original)
        self.assertEqual(output.dtype, torch.float32)
        np.testing.assert_array_equal(original.numpy(), self.ramp.numpy())
        saved = np.clip(255.0 * output.cpu().numpy(), 0, 255).astype(np.uint8)
        expected = _mark((self.ramp.numpy() * 255).astype(np.uint8))
        np.testing.assert_array_equal(saved, expected)
        self.assertEqual(self.nodes.mark_rgb.call_args.args[1:],
                         ("Independent", "ComfyUI", "unspecified", "unspecified", "created", False))
        self.nodes.sign_png.assert_not_called()

    def test_default_png_is_locally_marked_and_excludes_prompt(self):
        with patch.dict(os.environ, OPENPIXELMARK_TOKEN="fixture-secret"):
            batch, = self.finalize(self.ramp, allow_upload=True, prompt={"text": "not shared"},
                                   extra_pnginfo={"workflow": {"info": "not shared"}})
        self.assertIsInstance(batch, tuple)
        self.assertIsInstance(batch[0], bytes)
        self.assertNotIn(b"fixture-secret", batch[0])
        with Image.open(io.BytesIO(batch[0])) as image:
            np.testing.assert_array_equal(np.asarray(image), _mark((self.ramp[0].numpy() * 255).astype(np.uint8)))
            self.assertEqual(image.text, {})
        self.nodes.sign_png.assert_not_called()

    def test_signing_requires_explicit_permission_and_fails_closed(self):
        for options in ({"watermark": False}, {"sign": True}, {"sign": True, "allow_upload": "false"},
                        {"sign": 1, "allow_upload": True}, {"include_workflow": 1}):
            with self.assertRaises(ValueError):
                self.finalize(self.ramp, **options)
        self.nodes.mark_rgb.assert_not_called()
        self.nodes.sign_png.assert_not_called()
        self.nodes.sign_png.side_effect = RuntimeError("Offline")
        with self.assertRaisesRegex(RuntimeError, "Offline"):
            self.finalize(self.ramp, sign=True, allow_upload=True)

    def test_signing_without_remarking_and_workflow_opt_in(self):
        for disabled in (False, True):
            self.nodes.args.disable_metadata = disabled
            prompt, extra = {"1": "test"}, {"workflow": {"foo": 2}}
            batch, = self.finalize(self.ramp, watermark=False, sign=True, allow_upload=True,
                                   include_workflow=True, prompt=prompt, extra_pnginfo=extra)
            original = self.nodes.sign_png.call_args.args[0]
            self.assertEqual(len(batch[0]), len(original) + 96)
            with Image.open(io.BytesIO(batch[0])) as image:
                np.testing.assert_array_equal(np.asarray(image), (self.ramp[0].numpy() * 255).astype(np.uint8))
                expected = {} if disabled else {"prompt": prompt, **extra}
                self.assertEqual({k: json.loads(v) for k, v in image.text.items()}, expected)
        self.nodes.mark_rgb.assert_not_called()

    def test_signed_batch_is_saved_unchanged_under_unique_names(self):
        images = torch.cat([self.ramp, 1.0 - self.ramp])[..., :3]
        batch, = self.finalize(images, sign=True, allow_upload=True, provider="Demo", system="Tool",
                               version="1", model_id="demo/demo", action="altered", assistive=True)
        self.assertEqual(self.nodes.mark_rgb.call_count, 2)
        self.assertEqual(self.nodes.sign_png.call_count, 2)
        self.assertEqual(self.nodes.mark_rgb.call_args.args[1:], ("Demo", "Tool", "1", "demo/demo", "altered", True))
        for i, upload in enumerate(self.nodes.sign_png.call_args_list):
            self.assertEqual(batch[i], _signed(upload.args[0]))
            with Image.open(io.BytesIO(upload.args[0])) as image:
                np.testing.assert_array_equal(np.asarray(image), _mark((images[i].numpy() * 255).astype(np.uint8)))
        prior = self.output / "studio" / "320x320_0_00001_.png"
        prior.parent.mkdir()
        prior.write_bytes(b"untouched")
        results = self.save(batch, "studio/%width%x%height%_%batch_num%")["ui"]["images"]
        self.assertEqual(prior.read_bytes(), b"untouched")
        for i, entry in enumerate(results):
            self.assertEqual(entry, {"filename": f"320x320_{i}_{i+2:05}_.png", "type": "output", "subfolder": "studio"})
            self.assertEqual((self.output / entry["subfolder"] / entry["filename"]).read_bytes(), batch[i])

    def test_collision_during_parallel_save_preserves_every_copy(self):
        batch, = self.finalize(self.ramp)
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(lambda _: self.save(batch)["ui"]["images"][0], range(6)))
        files = {self.output / row["filename"] for row in rows}
        self.assertEqual(len(files), 6)
        self.assertTrue(all(path.read_bytes() == batch[0] for path in files))

    def test_rejects_oversize_or_invalid_input_without_uploading(self):
        for images in (self.ramp[:, :319], self.ramp[:0], self.ramp[..., :2], self.ramp[0],
                       self.ramp * float("nan"), torch.empty(1, 1, 1, 3).expand(1, 4000, 2001, 3)):
            with self.assertRaises(ValueError):
                self.finalize(images, sign=True, allow_upload=True)
            with self.assertRaises(ValueError):
                self.watermark.watermark_images(images)
        batch, = self.finalize(self.ramp)
        with patch.object(self.nodes, "_PNG_LIMIT", len(batch[0]) + 95):
            with self.assertRaises(ValueError):
                self.finalize(self.ramp, sign=True, allow_upload=True)
        self.nodes.sign_png.assert_not_called()

    def test_rejects_invalid_save_targets_and_data(self):
        batch, = self.finalize(self.ramp)
        for prefix in ("../outside", str(self.output / "absolute")):
            with self.assertRaises(ValueError):
                self.save(batch, prefix)
        for bad in ((), batch[0], (bytearray(batch[0]),), (batch[0][:-100],)):
            with self.assertRaises((ValueError, OSError, SyntaxError)):
                self.save(bad)
        self.assertFalse(list(self.output.iterdir()))


if __name__ == "__main__":
    unittest.main()
