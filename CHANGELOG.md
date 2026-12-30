# Release notes

## 0.1.2

- Move BP1 packet encoding, image watermarking and readback to the native Blood SDK on Windows x64 and Apple Silicon. Keep the portable fallback and existing image node controls.
- Add **Mark an Edit**, a visual workflow and API prompt that crop and resize an input image before saving a PNG with the `altered` label.
- Preserve Git codec pins across upgrades. Older installations keep their previous selection with a warning. Run `python install.py --latest` to opt into the new SDK. Manager releases use the bundled codec.
- Verify image and packet round trips before activating a Git codec. Signing and uploads remain opt-in.

## 0.1.1

- Add two visual workflows and matching thumbnails to the ComfyUI template browser.
- Move API prompts to `api_examples/` so Manager no longer lists them as canvas workflows. The node code, codec and signing defaults are unchanged.

## 0.1.0

- Add local BP1 image watermarking before Save Image, with configurable public provenance fields.
- Add opt-in creator signing and a PNG saver that preserves the exact signature bytes.
- Include the BP1 codec, Blood source, verified Windows x64 and Apple Silicon libraries, and a portable NumPy implementation.
- Provide a local interface for compatible VAE Decode nodes. Stock ComfyUI can use the three standalone nodes without a core patch.
