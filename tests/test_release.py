"""Integration checks for the exact codec used by Manager installations."""
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import torch

ROOT = Path(__file__).resolve().parents[1]


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("_opm_release", ROOT / "__init__.py")
        self.package = importlib.util.module_from_spec(spec)
        modules = patch.dict(sys.modules, {
            "_opm_release": self.package,
            "folder_paths": SimpleNamespace(),
            "comfy.cli_args": SimpleNamespace(args=SimpleNamespace(disable_metadata=False)),
            "comfyui_version": SimpleNamespace(__version__="0.50.0"),
        })
        modules.start()
        self.addCleanup(modules.stop)
        spec.loader.exec_module(self.package)
        codec = self.package.opm_codec
        codec.ROOT = ROOT / ".absent-for-registry-test"
        self.writer = self.package.NODE_CLASS_MAPPINGS["OPMPixelWatermark"]
        self.reader = codec.load_codec()[1]
        self.assertEqual(Path(self.reader.__file__).parent, ROOT / "codec" / "bp1")
        self.source = torch.rand((1, 352, 384, 4), generator=torch.Generator().manual_seed(42))

    def read(self, image):
        return self.reader.extract((image[0].numpy() * 255).astype(np.uint8), search_crop=False)

    def test_local_default_retains_original_and_alpha(self):
        snapshot = self.source.clone()
        with patch.object(self.package.opm_nodes, "sign_png") as sign:
            out = self.writer.watermark_vae_decode(self.source)
            self.assertTrue(torch.equal(snapshot, self.source))
            self.assertTrue(torch.equal(out[..., 3], self.source[..., 3]))
            record = self.read(out)
            self.assertEqual(record["action"], "created")
            self.assertEqual(record["version"], "0.50.0")
            self.assertIs(self.writer.watermark_vae_decode(out), out)
            final, = self.writer().watermark_images(out)
            self.assertEqual(self.read(final), record)
            with self.assertRaisesRegex(ValueError, "Existing BP1"):
                self.writer().watermark_images(out, model_id="another-model")
            sign.assert_not_called()

    def test_batch_and_portable_readback(self):
        out = self.writer.watermark_vae_decode(self.source, action="altered")
        pair = torch.cat((out, self.source))
        with patch.object(self.reader, "_library", return_value=None):
            result = self.writer.watermark_vae_decode(pair)
            self.assertEqual(self.read(result)["action"], "altered")
            self.assertTrue(torch.equal(result[:1], out))
            self.assertEqual(self.read(result[1:])["action"], "created")
            self.assertNotEqual(self.read(result)["uid"], self.read(result[1:])["uid"])

    def test_unsupported_decodes_and_invalid_action(self):
        for item in (self.source[:, :100], self.source.half(), self.source[..., :1], self.source[None]):
            with self.assertLogs(level="WARNING"):
                self.assertIs(self.writer.watermark_vae_decode(item), item)
        with self.assertRaises(ValueError):
            self.writer.watermark_vae_decode(self.source, action="other")
