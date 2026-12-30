# Release notes

## 0.1.1

- Add two visual workflows and matching thumbnails to the ComfyUI template browser.
- Move API prompts to `api_examples/` so Manager no longer lists them as canvas workflows. The node code, codec and signing defaults are unchanged.

## 0.1.0

- Add local BP1 image watermarking before Save Image, with configurable public provenance fields.
- Add opt-in creator signing and a PNG saver that preserves the exact signature bytes.
- Include the BP1 codec, Blood source, verified Windows x64 and Apple Silicon libraries, and a portable NumPy implementation.
- Provide a local interface for compatible VAE Decode nodes. Stock ComfyUI can use the three standalone nodes without a core patch.
