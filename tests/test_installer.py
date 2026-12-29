"""Offline tests of codec selection, archive checks and activation."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import install as installer


OLD = "a" * 40
NEW = "b" * 40
LATEST = "https://api.github.com/repos/artokun/openpixelmark/commits/main"
ARCHIVE = "https://codeload.github.com/artokun/openpixelmark/zip/" + NEW


def release(corrupt=None, missing=None):
    files = dict.fromkeys(installer.REQUIRED, b"fixture")
    sums = []
    for target in installer.TARGETS:
        data = target.encode()
        sums.append(f"{hashlib.sha256(data).hexdigest()}  {target}\n")
        files["bp1/native/" + target] = b"changed" if corrupt == target else data
    files["bp1/native/SHA256SUMS"] = "".join(sums).encode()
    files["unlisted.py"] = b"ignored"
    stream = io.BytesIO()
    with ZipFile(stream, "w") as package:
        for name, data in files.items():
            if name != missing:
                package.writestr(f"openpixelmark-{NEW}/{name}", data)
    return stream.getvalue()


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / ".opm"
        self.root.mkdir()
        self.pointer = self.root / "current"
        self.pointer.write_text(OLD + "\n", encoding="ascii")
        self.target = self.root / NEW
        self.urls = {LATEST: json.dumps({"sha": NEW}).encode(), ARCHIVE: release()}
        self.payload, self.watermark = Mock(), Mock()
        self.watermark.extract.return_value = self.payload.new_record.return_value
        self.watermark._library.return_value = None
        self.replace("ROOT", self.root)
        self.open = self.replace("urlopen", Mock(side_effect=self.respond))
        self.load = self.replace("import_codec", Mock(return_value=(self.payload, self.watermark)))

    def replace(self, name, value):
        change = patch.object(installer, name, value)
        self.addCleanup(change.stop)
        return change.start()

    def respond(self, request, timeout):
        url = request.full_url
        response = io.BytesIO(self.urls[url])
        response.geturl = lambda: url
        return response

    def assert_previous(self):
        self.assertEqual(self.pointer.read_text(encoding="ascii"), OLD + "\n")

    def test_isolated_cli_finds_adjacent_codec_from_another_directory(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(installer.__file__).resolve()), "--help"],
            cwd=self.root, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--revision", result.stdout)

    def test_latest_selects_one_revision_and_only_extracts_listed_files(self):
        with patch("builtins.print") as message:
            installer.install()
        self.assertEqual([c.args[0].full_url for c in self.open.call_args_list], [LATEST, ARCHIVE])
        self.assertFalse((self.target / "unlisted.py").exists())
        self.load.assert_called_once_with(self.target, NEW)
        self.watermark.extract.assert_called_once_with(self.watermark.embed.return_value, search_crop=False)
        self.assertEqual(self.pointer.read_text(encoding="ascii"), NEW + "\n")
        self.assertIn("portable NumPy", message.call_args.args[0])

    def test_pinned_revision_reuses_and_rechecks_cached_binaries_offline(self):
        with patch("builtins.print"):
            installer.install(NEW)
            self.assertEqual(self.open.call_count, 1)
            self.assertEqual(self.open.call_args.args[0].full_url, ARCHIVE)
            self.open.reset_mock()
            installer.install(NEW)
        self.open.assert_not_called()
        self.pointer.write_text(OLD + "\n", encoding="ascii")
        (self.target / "bp1/native" / installer.TARGETS[0]).write_bytes(b"changed")
        self.load.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "Checksum failed"):
            installer.install(NEW)
        self.assert_previous()
        self.open.assert_not_called()
        self.load.assert_not_called()

    def test_bad_checksum_stops_before_import_or_activation(self):
        for target in installer.TARGETS:
            with self.subTest(target=target):
                self.urls[ARCHIVE] = release(corrupt=target)
                with self.assertRaisesRegex(RuntimeError, "Checksum failed"):
                    installer.install(NEW)
                self.assert_previous()
                self.assertFalse(self.target.exists())
                self.load.assert_not_called()

    def test_missing_member_discards_incomplete_release(self):
        self.urls[ARCHIVE] = release(missing="bp1/payload.py")
        with self.assertRaises(KeyError):
            installer.install(NEW)
        self.assert_previous()
        self.assertFalse(self.target.exists())
        self.load.assert_not_called()

    def test_failed_round_trip_keeps_previous_revision(self):
        self.watermark.extract.return_value = None
        with self.assertRaisesRegex(RuntimeError, "self-test failed"):
            installer.install(NEW)
        self.assert_previous()

    def test_invalid_pin_rejected_before_download(self):
        for pin in ("main", NEW[:12], "Z" * 40):
            with self.subTest(pin=pin), self.assertRaises(ValueError):
                installer.install(pin)
        self.assert_previous()
        self.open.assert_not_called()

    def test_redirect_and_excess_bytes_are_rejected(self):
        self.open.side_effect = lambda request, timeout: self.respond(installer.Request(ARCHIVE), timeout)
        with self.assertRaisesRegex(RuntimeError, "redirect"):
            installer.install()
        self.open.side_effect = self.respond
        with self.assertRaisesRegex(RuntimeError, "response size"):
            installer.download(LATEST, len(self.urls[LATEST]) - 1)
        self.assert_previous()
        self.load.assert_not_called()
