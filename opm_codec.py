"""Use one complete revision of the standalone BP1 distribution, never a global bp1 module."""

import importlib
import importlib.util
import logging
import re
import sys
from functools import lru_cache
from pathlib import Path
from threading import RLock

ROOT = Path(__file__).resolve().parent / ".opm"
BUNDLE = ROOT.parent / "codec"
BUNDLED_REVISION = (BUNDLE / "REVISION").read_text(encoding="ascii").strip()
LOCK = RLock()


def import_codec(folder, revision):
    package = "_opm_bp1_" + revision
    with LOCK:
        if package not in sys.modules:
            spec = importlib.util.spec_from_file_location(package, folder / "bp1" / "__init__.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[package] = module
            try:
                spec.loader.exec_module(module)
            except Exception:
                del sys.modules[package]
                raise
        return tuple(importlib.import_module(package + "." + name) for name in ("payload", "watermark"))


def selection(root):
    """Read one atomic pointer. A single line predates explicit pin tracking."""
    path = root / "current"
    if not path.exists():
        return None, None
    lines = path.read_text(encoding="ascii").splitlines()
    if not lines or not re.fullmatch("[0-9a-f]{40}", lines[0]):
        raise ValueError("Invalid codec revision")
    revision = lines[0]
    if len(lines) == 1:
        logging.warning(
            "OpenPixelMark retained legacy selection %s because it may be pinned. "
            "Run python install.py --latest for the updated SDK or --revision %s to confirm the pin.",
            revision, revision,
        )
        return revision, "legacy"
    if lines[1:] == ["pin"]:
        return revision, "pin"
    if len(lines) == 2 and re.fullmatch("latest [0-9a-f]{40}", lines[1]):
        # A stale automatic cache must never mask a newer node bundle.
        if lines[1] != "latest " + BUNDLED_REVISION:
            return None, None
        return revision, "latest"
    raise ValueError("Invalid codec selection")


@lru_cache(maxsize=1)
def load_codec():
    # Manager releases contain a complete, versioned snapshot. Only the Git
    # distribution includes an installer that can select a different revision.
    try:
        if (ROOT.parent / "install.py").is_file():
            revision, _ = selection(ROOT)
            if revision and revision != BUNDLED_REVISION:
                return import_codec(ROOT / revision, revision)
    except (OSError, ValueError, ImportError) as exc:
        raise RuntimeError(
            "Repair the codec selection with install.py --latest or --revision COMMIT, then restart ComfyUI."
        ) from exc
    from .codec.bp1 import payload, watermark
    return payload, watermark


def mark_rgb(pixels, provider, system, version, model_id, action, assistive):
    payload, watermark = load_codec()
    existing = watermark.extract(pixels, search_crop=False)
    if existing is not None:
        if (existing["provider"] == provider and existing["system"] == system
                and version in ("unspecified", existing["version"])
                and model_id in ("unspecified", existing["model_id"])
                and existing["action"] == action and existing["assistive"] is assistive):
            return pixels
        raise ValueError(
            "Existing BP1 labels differ. Use an unmarked source or disable the earlier "
            "watermark step before adding your labels. To sign alone, switch watermark off."
        )
    record = payload.new_record(provider, system, version, model_id, action, assistive)
    # embed returns a copy and checks exact BP1 recovery before returning.
    return watermark.embed(pixels, record)
