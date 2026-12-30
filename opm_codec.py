"""Use one complete revision of the standalone BP1 distribution, never a global bp1 module."""

import importlib
import importlib.util
import re
import sys
from functools import lru_cache
from pathlib import Path
from threading import RLock

ROOT = Path(__file__).resolve().parent / ".opm"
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


@lru_cache(maxsize=1)
def load_codec():
    # Manager releases contain a complete, versioned snapshot. Only the Git
    # distribution includes an installer that can select a different revision.
    if not (ROOT.parent / "install.py").is_file() or not (ROOT / "current").exists():
        from .codec.bp1 import payload, watermark
        return payload, watermark

    try:
        revision = (ROOT / "current").read_text("ascii").strip()
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError("Invalid revision")
        return import_codec(ROOT / revision, revision)
    except (OSError, ValueError, ImportError) as exc:
        raise RuntimeError("Run python install.py in ComfyUI-OpenPixelMark, then restart ComfyUI.") from exc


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
