"""Offline tests of codec selection, archive checks and activation."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import install as installer
import opm_codec


OLD = "a" * 40
NEW = "b" * 40
LATEST = "https://api.github.com/repos/artokun/openpixelmark/commits/main"
ARCHIVE = "https://codeload.github.com/artokun/openpixelmark/zip/" + NEW


def release(corrupt=None, missing=None, legacy=False):
    files = dict.fromkeys(installer.LEGACY if legacy else installer.REQUIRED, b"fixture")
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
        self.payload.decode.return_value = self.payload.new_record.return_value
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
            installer.install(latest=True)
        self.assertEqual([c.args[0].full_url for c in self.open.call_args_list], [LATEST, ARCHIVE])
        self.assertFalse((self.target / "unlisted.py").exists())
        self.load.assert_called_once_with(self.target, NEW)
        self.watermark.extract.assert_called_once_with(self.watermark.embed.return_value, search_crop=False)
        self.assertEqual(opm_codec.selection(self.root), (NEW, "latest"))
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
            installer.install(latest=True)
        self.open.side_effect = self.respond
        with self.assertRaisesRegex(RuntimeError, "response size"):
            installer.download(LATEST, len(self.urls[LATEST]) - 1)
        self.assert_previous()
        self.load.assert_not_called()

    def test_upgrading_ignores_only_old_automatic_versions(self):
        self.pointer.unlink()
        with patch("builtins.print"):
            installer.install()
        self.assertEqual(opm_codec.selection(self.root), (NEW, "latest"))
        with patch.object(opm_codec, "BUNDLED_REVISION", "c" * 40):
            self.assertEqual(opm_codec.selection(self.root), (None, None))
        with patch("builtins.print"):
            installer.install(NEW)
        with patch.object(opm_codec, "BUNDLED_REVISION", "c" * 40):
            self.assertEqual(opm_codec.selection(self.root), (NEW, "pin"))

    def test_ambiguous_legacy_selection_warns_and_remains_intact(self):
        self.pointer.write_text(NEW + "\n", encoding="ascii")
        self.urls[ARCHIVE] = release(legacy=True)
        with self.assertLogs(level="WARNING") as messages, patch("builtins.print"):
            installer.install()
        self.assertIn("--latest", messages.output[0])
        self.assertEqual(self.pointer.read_text(encoding="ascii"), NEW + "\n")
        self.assertEqual(self.open.call_count, 1)
        self.load.assert_called_once_with(self.target, NEW)

    def test_pin_is_sticky_until_explicitly_reset(self):
        self.urls[ARCHIVE] = release(legacy=True)
        with patch("builtins.print"):
            installer.install(NEW)
            self.open.reset_mock()
            installer.install()
            self.open.assert_not_called()
            self.assertEqual(opm_codec.selection(self.root), (NEW, "pin"))
            installer.install(latest=True)
        self.assertEqual(opm_codec.selection(self.root), (installer.BUNDLED_REVISION, "latest"))
        self.load.assert_called_with(installer.BUNDLE, installer.BUNDLED_REVISION)

    def test_clean_install_prefers_bundle_if_main_predates_sdk(self):
        self.pointer.unlink()
        self.urls[ARCHIVE] = release(legacy=True)
        with patch("builtins.print"):
            installer.install()
        self.assertEqual(opm_codec.selection(self.root), (installer.BUNDLED_REVISION, "latest"))
        self.load.assert_called_once_with(installer.BUNDLE, installer.BUNDLED_REVISION)

    def test_incomplete_sdk_is_never_treated_as_legacy(self):
        for missing in installer.SDK_FILES:
            with self.subTest(missing=missing):
                self.urls[ARCHIVE] = release(missing=missing)
                with self.assertRaises(KeyError):
                    installer.install(latest=True)
                self.assert_previous()
                self.assertFalse(self.target.exists())
                self.load.assert_not_called()

    def test_failed_packet_round_trip_keeps_previous_revision(self):
        self.payload.decode.return_value = None
        with self.assertRaisesRegex(RuntimeError, "self-test failed"):
            installer.install(NEW)
        self.assert_previous()

    def test_malformed_selection_fails_closed_until_explicit_reset(self):
        self.pointer.write_text("../cache\n", encoding="ascii")
        with self.assertRaises(ValueError):
            installer.install()
        self.open.assert_not_called()
        with patch("builtins.print"):
            installer.install(latest=True)
        self.assertEqual(opm_codec.selection(self.root), (NEW, "latest"))


class BundleTests(unittest.TestCase):
    def test_installer_and_manager_ship_the_same_codec(self):
        paths = {str(path.relative_to(installer.BUNDLE).as_posix()) for path in installer.BUNDLE.rglob("*")
                 if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store"}
        expected = set(installer.REQUIRED) - {"LICENSE"}
        expected.update("bp1/native/" + name for name in installer.TARGETS)
        self.assertEqual(paths, expected | {"REVISION"})
        installer.verify(installer.BUNDLE)

    def test_reviewed_revision_is_available_offline(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(installer, "ROOT", Path(tmp)), \
                patch.object(installer, "download") as network, patch("builtins.print"):
            installer.install(installer.BUNDLED_REVISION)
            network.assert_not_called()
            self.assertEqual(opm_codec.selection(Path(tmp)), (installer.BUNDLED_REVISION, "pin"))

    @unittest.skipUnless(os.environ.get("OPENPIXELMARK_CHECKOUT"), "Optional local SDK checkout")
    def test_bundle_matches_pinned_git_commit(self):
        revision = installer.BUNDLED_REVISION
        archive = subprocess.check_output([
            "git", "-C", os.environ["OPENPIXELMARK_CHECKOUT"], "archive", "--format=zip",
            f"--prefix=openpixelmark-{revision}/", revision,
        ])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer.unpack(archive, revision, root)
            installer.verify(root)
            for file in root.rglob("*"):
                if file.is_file():
                    rel = file.relative_to(root)
                    base = installer.BUNDLE.parent if rel.name == "LICENSE" else installer.BUNDLE
                    self.assertTrue(file.read_bytes() == (base / rel).read_bytes(), str(rel))
