"""Local BP1 pixel marking and optional creator signing at final PNG export."""

import io
import json
import logging
from pathlib import Path

import folder_paths
import numpy as np
import torch
from comfy.cli_args import args
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from .opm_client import sign_png
from .opm_codec import mark_rgb

_CATEGORY = "image/OpenPixelMark"
_PNG_LIMIT = 12 * 1024 * 1024
_PROOF_BYTES = 96
_LABELS = {
    "provider": ("STRING", {"default": "Independent", "tooltip": "Public provider name."}),
    "system": ("STRING", {"default": "ComfyUI", "tooltip": "System used to create or edit the image."}),
    "version": ("STRING", {"default": "unspecified", "tooltip": "Public system version."}),
    "model_id": ("STRING", {"default": "unspecified", "tooltip": "Public model name or owner/model. Avoid paths and personal data."}),
    "action": (["created", "altered"],),
    "assistive": ("BOOLEAN", {"default": False, "tooltip": "Is the system primarily designed as assistive technology?"}),
}


def _dimensions(width, height):
    if min(width, height) < 320 or width * height > 8_000_000:
        raise ValueError("Use at least 320 pixels per side and at most 8 million pixels.")


def _validate_batch(images):
    if images.ndim != 4 or not images.shape[0] or images.shape[-1] not in (3, 4):
        raise ValueError("Expected a nonempty ComfyUI batch of RGB or RGBA images.")
    _dimensions(images.shape[2], images.shape[1])


def _pixels(images, labels):
    for image in images:
        # Use the same clipping and truncation as SaveImage. bfloat16 needs
        # conversion before NumPy can read it.
        cpu = image.detach().cpu()
        array = (cpu.float() if cpu.dtype == torch.bfloat16 else cpu).numpy()
        if not np.isfinite(array).all():
            raise ValueError("Image contains non-finite values.")
        pixels = np.clip(255.0 * array, 0, 255).astype(np.uint8)
        if labels is not None:
            pixels = mark_rgb(pixels, *labels)
        yield pixels


def _metadata(include_workflow, prompt, extra_pnginfo):
    if not include_workflow or args.disable_metadata:
        return None
    metadata = PngInfo()
    if prompt is not None:
        metadata.add_text("prompt", json.dumps(prompt))
    for name, value in (extra_pnginfo or {}).items():
        metadata.add_text(name, json.dumps(value))
    return metadata


class _ImageOperation:
    CATEGORY = _CATEGORY

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # A fresh execution issues a fresh record and checks current permission.
        return float("nan")


class OPMPixelWatermark(_ImageOperation):
    FUNCTION = "watermark_images"
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("images",)
    DESCRIPTION = "Add an invisible BP1 image watermark locally before Save Image. No upload or creator signature."
    SEARCH_ALIASES = ["invisible watermark", "image provenance", "digital watermark", "BP1"]

    @classmethod
    def watermark_vae_decode(cls, images, *, action="created"):
        """Local-only integration for the optional ComfyUI VAE Decode hook."""
        from .opm_codec import load_codec

        if (images.ndim != 4 or not images.shape[0] or images.shape[-1] not in (3, 4)
                or images.dtype != torch.float32 or min(images.shape[1:3]) < 320
                or images.shape[1] * images.shape[2] > 8_000_000):
            logging.warning("OpenPixelMark skipped unsupported VAE output. Use the final watermark node on RGB images.")
            return images
        if action not in ("created", "altered"):
            raise ValueError("Choose created or altered for the VAE disclosure.")
        try:
            from comfyui_version import __version__ as version
        except ImportError:
            version = "unspecified"
        payload, watermark = load_codec()
        output = None
        for i, pixels in enumerate(_pixels(images, None)):
            if watermark.extract(pixels, search_crop=False) is not None:
                continue
            record = payload.new_record("Independent", "ComfyUI", version, "unspecified", action)
            marked = watermark.embed(pixels, record)
            if output is None:
                output = images.clone()
            # Leave unchanged channels, alpha and sub-byte precision intact.
            mask = torch.from_numpy(marked != pixels).to(images.device)
            values = torch.from_numpy(marked).float().div_(255.0).to(images.device)
            output[i].copy_(torch.where(mask, values, images[i]))
        return images if output is None else output

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"images": ("IMAGE",), **_LABELS}}

    def watermark_images(self, images, provider="Independent", system="ComfyUI", version="unspecified",
                         model_id="unspecified", action="created", assistive=False):
        _validate_batch(images)
        labels = (provider, system, version, model_id, action, assistive)
        output = torch.empty_like(images, dtype=torch.float32)
        for i, pixels in enumerate(_pixels(images, labels)):
            # Do the division once on CPU. All 256 levels round trip through
            # the standard SaveImage float32 multiplication and truncation.
            output[i].copy_(torch.from_numpy(pixels).float().div_(255.0))
        return (output,)


class OPMCreateSignature(_ImageOperation):
    FUNCTION = "sign_images"
    SEARCH_ALIASES = ["sign PNG", "creator signature", "provenance", "watermark"]
    RETURN_TYPES = ("OPM_FINAL_PNG",)
    RETURN_NAMES = ("final_png",)
    DESCRIPTION = (
        "Watermark locally, optionally sign the final file through OpenPixelMark, or sign alone. "
        "Connect to Save OpenPixelMark PNG to preserve the exact bytes."
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                **_LABELS,
                "watermark": ("BOOLEAN", {"default": True, "tooltip": "Embed a public BP1 record locally."}),
                "sign": ("BOOLEAN", {
                    "default": False, "tooltip": "Use the authorized creator account to sign each PNG online.",
                }),
                "allow_upload": ("BOOLEAN", {
                    "default": False, "tooltip": "Allow sending the final PNG and its metadata to openpixelmark.com for signing.",
                }),
                "include_workflow": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Include prompt and workflow metadata. Check for secrets before sharing or signing online.",
                }),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO"},
        }

    def sign_images(self, images, provider="Independent", system="ComfyUI", version="unspecified",
                    model_id="unspecified", action="created", assistive=False, watermark=True, sign=False,
                    allow_upload=False, include_workflow=False, prompt=None, extra_pnginfo=None):
        if not all(type(flag) is bool for flag in (watermark, sign, allow_upload, include_workflow)):
            raise ValueError("Watermark, sign, allow_upload and include_workflow must be booleans.")
        if not (watermark or sign):
            raise ValueError("Enable watermark or sign.")
        if sign and not allow_upload:
            raise ValueError("Enable allow_upload to send each PNG to OpenPixelMark for creator signing.")
        _validate_batch(images)
        metadata = _metadata(include_workflow, prompt, extra_pnginfo)
        labels = (provider, system, version, model_id, action, assistive) if watermark else None
        batch = []
        for pixels in _pixels(images, labels):
            with io.BytesIO() as stream:
                Image.fromarray(pixels).save(stream, format="PNG", pnginfo=metadata, compress_level=4)
                png = stream.getvalue()
            if len(png) + (_PROOF_BYTES if sign else 0) > _PNG_LIMIT:
                raise ValueError("The final PNG would exceed 12 MiB. Reduce the image size or remove metadata.")
            batch.append(sign_png(png) if sign else png)
        return (tuple(batch),)


def _write_new(folder, stem, counter, png):
    # get_save_image_path suggests a counter. Another writer may claim it
    # between that directory scan and our open, so always create exclusively.
    while True:
        filename = f"{stem}_{counter:05}_.png"
        try:
            stream = (folder / filename).open("xb")
        except FileExistsError:
            counter += 1
            continue
        with stream:
            stream.write(png)
        return filename, counter + 1


class OPMSaveSignedImage:
    CATEGORY = _CATEGORY
    FUNCTION = "save_images"
    SEARCH_ALIASES = ["save signed PNG", "save image", "signature"]
    RETURN_TYPES = ()
    OUTPUT_NODE = True
    DESCRIPTION = "Save each final OpenPixelMark PNG byte-for-byte. Re-encoding can invalidate a creator signature."

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "final_png": ("OPM_FINAL_PNG",),
            "filename_prefix": ("STRING", {"default": "OpenPixelMark"}),
        }}

    def save_images(self, final_png, filename_prefix="OpenPixelMark"):
        if not isinstance(final_png, tuple) or not final_png:
            raise ValueError("Expected a batch from Watermark and Sign (OpenPixelMark).")
        for i, png in enumerate(final_png):
            if not isinstance(png, bytes) or len(png) > _PNG_LIMIT:
                raise ValueError("Expected final PNG bytes up to 12 MiB.")
            with Image.open(io.BytesIO(png), formats=("PNG",)) as image:
                _dimensions(*image.size)
                if i == 0:
                    width, height = image.size
                image.verify()

        output = Path(folder_paths.get_output_directory()).resolve()
        prefix = Path(filename_prefix)
        if prefix.anchor or ".." in prefix.parts or not (output / prefix).resolve().is_relative_to(output):
            raise ValueError("Choose a file prefix within the output directory.")
        directory, name, counter, subfolder, _ = folder_paths.get_save_image_path(
            filename_prefix, str(output), width, height
        )
        folder = Path(directory).resolve()
        if not folder.is_relative_to(output) or name != Path(name).name:
            raise ValueError("Choose a file prefix within the output directory.")
        results = []
        for i, png in enumerate(final_png):
            stem = name.replace("%batch_num%", str(i))
            filename, counter = _write_new(folder, stem, counter, png)
            results.append({"filename": filename, "subfolder": subfolder, "type": "output"})
        return {"ui": {"images": results}}


NODE_CLASS_MAPPINGS = {
    cls.__name__: cls for cls in (OPMPixelWatermark, OPMCreateSignature, OPMSaveSignedImage)
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "OPMPixelWatermark": "Watermark Image (OpenPixelMark)",
    "OPMCreateSignature": "Watermark and Sign (OpenPixelMark)",
    "OPMSaveSignedImage": "Save OpenPixelMark PNG",
}
