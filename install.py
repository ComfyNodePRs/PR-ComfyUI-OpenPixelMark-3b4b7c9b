"""Install or update the official codec on explicit invocation, never at node execution."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

# Isolated interpreters such as Windows portable Python can omit the script directory.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from opm_codec import BUNDLE, BUNDLED_REVISION, ROOT, import_codec, selection

SOURCE = "artokun/openpixelmark"
LEGACY = ("LICENSE", "BUILD.md", "bp1/__init__.py", "bp1/chroma.py", "bp1/payload.py",
            "bp1/portable.py", "bp1/watermark.py", "bp1/native/SHA256SUMS",
            "bp1/native/BLOOD-LICENSE", "bp1/native/lib.blood", "bp1/native/package.blood",
            "bp1/native/tests.blood")
SDK_FILES = (
    "bp1/_blood.py", "bp1/_mp4_layout.py", "bp1/native/include/pixelmark.h",
    *("bp1/native/" + name + ".blood" for name in (
        "abi", "mp4_layout", "mp4_tests", "record", "recovery", "recovery_tests",
        "sdk", "soft", "video", "video_tests", "wire", "wire_tables", "wire_tests",
    )),
)
REQUIRED = LEGACY + SDK_FILES
TARGETS = ("darwin-arm64/pixelmark.dylib", "windows-x86_64/pixelmark.dll")


def download(url, limit):
    request = Request(url, headers={"User-Agent": "ComfyUI-OpenPixelMark-installer/1"})
    with urlopen(request, timeout=45) as response:
        if response.geturl() != url:
            raise RuntimeError("Unexpected GitHub redirect")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise RuntimeError("Unexpected GitHub response size")
        return data


def unpack(archive, revision, folder):
    # Do not extract arbitrary paths or run build scripts from an archive.
    with ZipFile(io.BytesIO(archive)) as package:
        prefix = "openpixelmark-" + revision + "/"
        members = set(package.namelist())
        required = REQUIRED if any(prefix + name in members for name in SDK_FILES) else LEGACY
        for name in (*required, *("bp1/native/" + path for path in TARGETS)):
            member = package.getinfo(prefix + name)
            if member.file_size > 8 * 1024 * 1024:
                raise ValueError("Codec file too large")
            path = folder / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(package.read(member))


def verify(folder):
    native = folder / "bp1" / "native"
    entries = (native / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    hashes = {name: checksum for checksum, name in (line.split() for line in entries)}
    for name in TARGETS:
        if hashes.get(name) != hashlib.sha256((native / name).read_bytes()).hexdigest():
            raise RuntimeError("Checksum failed for " + name)


def self_test(folder, revision):
    import numpy as np

    payload, watermark = import_codec(folder, revision)
    record = payload.new_record("Test", "OpenPixelMark", "1", "test", "created")
    marked = watermark.embed(np.full((320, 320, 3), 128, dtype=np.uint8), record)
    if watermark.extract(marked, search_crop=False) != record or payload.decode(payload.encode(record)) != record:
        raise RuntimeError("BP1 installation self-test failed")
    return "Blood" if watermark._library() is not None else "portable NumPy"


def install(revision=None, *, latest=False):
    pinned = revision is not None
    keep_legacy = False
    if not pinned and not latest:
        current, mode = selection(ROOT)
        if mode in ("pin", "legacy"):
            revision = current
            pinned = True
            keep_legacy = mode == "legacy"
    if not pinned:
        revision = json.loads(download("https://api.github.com/repos/" + SOURCE + "/commits/main", 4 << 20))["sha"]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Use a full 40-character commit ID")
    ROOT.mkdir(exist_ok=True)
    target = BUNDLE if revision == BUNDLED_REVISION else ROOT / revision
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        if target != BUNDLE and not target.exists():
            staging = Path(tmp) / "release"
            archive = download("https://codeload.github.com/" + SOURCE + "/zip/" + revision, 32 << 20)
            unpack(archive, revision, staging)
            verify(staging)
            staging.rename(target)
        # Old main snapshots remain valid for explicit pins. Never automatically
        # downgrade the bundled SDK to the older tile-only implementation.
        if not pinned and not (target / "bp1" / "_blood.py").is_file():
            print("The current main predates this SDK. Using the bundled revision.")
            target, revision = BUNDLE, BUNDLED_REVISION
        verify(target)
        backend = self_test(target, revision)
        if not keep_legacy:
            mode = "pin" if pinned else "latest " + BUNDLED_REVISION
            pointer = Path(tmp) / "pointer"
            pointer.write_text(f"{revision}\n{mode}\n", encoding="ascii")
            os.replace(pointer, ROOT / "current")
    print(f"OpenPixelMark {revision} ready ({backend}, {mode.split()[0]}). Restart ComfyUI.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--revision", help="Pin a reviewed 40-character codec commit")
    group.add_argument("--latest", action="store_true", help="Clear an existing pin and follow compatible main updates")
    args = parser.parse_args()
    install(args.revision, latest=args.latest)
