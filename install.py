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

from opm_codec import ROOT, import_codec

SOURCE = "artokun/openpixelmark"
REQUIRED = ("LICENSE", "BUILD.md", "bp1/__init__.py", "bp1/chroma.py", "bp1/payload.py",
            "bp1/portable.py", "bp1/watermark.py", "bp1/native/SHA256SUMS",
            "bp1/native/BLOOD-LICENSE", "bp1/native/lib.blood", "bp1/native/package.blood",
            "bp1/native/tests.blood")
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
        for name in (*REQUIRED, *("bp1/native/" + path for path in TARGETS)):
            member = package.getinfo("openpixelmark-" + revision + "/" + name)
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


def install(revision=None):
    if not revision:
        revision = json.loads(download("https://api.github.com/repos/" + SOURCE + "/commits/main", 4 << 20))["sha"]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("Use a full 40-character commit ID")
    ROOT.mkdir(exist_ok=True)
    target = ROOT / revision
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        if not target.exists():
            staging = Path(tmp) / "release"
            archive = download("https://codeload.github.com/" + SOURCE + "/zip/" + revision, 32 << 20)
            unpack(archive, revision, staging)
            verify(staging)
            staging.rename(target)
        verify(target)
        payload, watermark = import_codec(target, revision)
        import numpy as np
        record = payload.new_record("Test", "OpenPixelMark", "1", "test", "created")
        marked = watermark.embed(np.full((320, 320, 3), 128, dtype=np.uint8), record)
        if watermark.extract(marked, search_crop=False) != record:
            raise RuntimeError("BP1 installation self-test failed")
        backend = "Blood" if watermark._library() is not None else "portable NumPy"
        pointer = Path(tmp) / "pointer"
        pointer.write_text(revision + "\n", encoding="ascii")
        os.replace(pointer, ROOT / "current")
    print(f"OpenPixelMark {revision} ready ({backend}). Restart ComfyUI.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", help="Pin a reviewed codec commit instead of latest main")
    install(parser.parse_args().revision)
