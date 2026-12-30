# OpenPixelMark for ComfyUI · Image watermarking and PNG signing

![OpenPixelMark image watermarking for ComfyUI with optional PNG signing and the Krea 2 Turbo lighthouse sample](https://raw.githubusercontent.com/artokun/ComfyUI-OpenPixelMark/main/assets/banner.png)

Add an invisible watermark before **Save Image**. Store the model, creation or edit status, content ID and time in the image pixels. Anyone can [check the saved image](https://openpixelmark.com/?view=human) for this public BP1 record, even when PNG metadata is off.

Watermarking runs locally without an account or API key. Optional **creator signing** ties the exact PNG to a public `@handle`. Signing and uploads are off by default. The watermark alone is unsigned.

[Install with Manager](https://registry.comfy.org/nodes/comfyui-openpixelmark) · [Example workflows](#example-workflows) · [Set up signing](#optional-creator-signing) · [Verify a file](#verify-a-file)

## Choose a workflow

Find all three nodes under **image → OpenPixelMark**. Connect the output of your **last** image edit, including any upscaling or color correction. Use one of these paths.

| Goal | Connections |
| --- | --- |
| Local watermark with the standard saver | `VAE Decode` → **Watermark Image (OpenPixelMark)** → `Save Image` |
| Watermark, creator signature or both | `VAE Decode` → **Watermark and Sign (OpenPixelMark)** → **Save OpenPixelMark PNG** |

**Watermark Image** (`OPMPixelWatermark`) returns a standard `IMAGE` batch. The stock saver applies its usual metadata settings.

**Watermark and Sign** (`OPMCreateSignature`) encodes each image once and returns `final_png` of type `OPM_FINAL_PNG`. Connect it directly to **Save OpenPixelMark PNG** (`OPMSaveSignedImage`). This saver writes the bytes unchanged and numbers the files in ComfyUI's output directory. Set `filename_prefix` to a name such as `OpenPixelMark/Portrait` for a subfolder.

| Final PNG mode | `watermark` | `sign` | `allow_upload` |
| --- | --- | --- | --- |
| Local watermark (default) | on | off | off |
| Watermark and creator signature | on | on | on |
| Creator signature only | off | on | on |

Enable at least one of `watermark` or `sign`. Signing requires upload permission and a valid authorization. A failed signing request stops the node. Leave `include_workflow` off to omit prompt and workflow metadata. Turning it on includes available metadata unless ComfyUI runs with `--disable-metadata`. **Anything included goes to the signing service and travels with the file.**

## Install

In **ComfyUI Manager**, search for **OpenPixelMark** by **artokun** and select version **0.1.1**. With Comfy CLI, run this in your ComfyUI workspace.

```sh
comfy node install comfyui-openpixelmark@0.1.1
```

Restart ComfyUI and search the node menu for `watermark`. The versioned package bundles the tested BP1 codec. An unversioned install can select **nightly**, which runs the Git installer. If Manager only lists nightly, you can also extract the [0.1.1 ZIP](https://github.com/artokun/ComfyUI-OpenPixelMark/releases/download/v0.1.1/comfyui-openpixelmark-0.1.1.zip) into `ComfyUI/custom_nodes/comfyui-openpixelmark`, install its `requirements.txt` in ComfyUI’s Python environment and restart.

### Git installation

Use the Python environment that runs ComfyUI. Review the custom node and [codec source](https://github.com/artokun/openpixelmark) before installing. Both run code on your computer.

From the ComfyUI directory with its Python environment active, run

```sh
git clone https://github.com/artokun/ComfyUI-OpenPixelMark.git custom_nodes/ComfyUI-OpenPixelMark
cd custom_nodes/ComfyUI-OpenPixelMark
python -m pip install -r requirements.txt
python install.py
```

For **Windows portable**, open PowerShell in the folder containing `ComfyUI` and `python_embeded` and run

```powershell
git clone https://github.com/artokun/ComfyUI-OpenPixelMark.git .\ComfyUI\custom_nodes\ComfyUI-OpenPixelMark
Set-Location .\ComfyUI\custom_nodes\ComfyUI-OpenPixelMark
..\..\..\python_embeded\python.exe -m pip install -r requirements.txt
..\..\..\python_embeded\python.exe install.py
```

Restart ComfyUI after installation. Run the remaining commands from the node directory. On Windows portable, substitute `..\..\..\python_embeded\python.exe` for `python`.

### Codec versions and updates

Update the registry version through Manager. It ships the [reviewed BP1 snapshot](https://github.com/artokun/openpixelmark/tree/6f424774f848566d80f2dbdb61fc4ca0a09f6801), its source and native checksums. It runs without an extra installer or a download at execution time. Do not install both the Git and Manager copies.

**Git checkout only.** `python install.py` resolves the current `main` commit of [artokun/openpixelmark](https://github.com/artokun/openpixelmark), downloads the required files into `.opm/<commit>` and checks both native libraries against the archive's SHA-256 manifest. These checks detect mismatched binaries. The manifest comes from the same source as the binaries, so trust in the publisher is still required.

The installer switches `.opm/current` only after a local embed and readback succeeds. Graph execution never checks for updates. To update, rerun `python install.py` and restart ComfyUI. To pin or return to a reviewed release, use the full 40-character commit ID. This example selects the revision used for the example workflows.

```sh
python install.py --revision 6f424774f848566d80f2dbdb61fc4ca0a09f6801
```

The [Blood libraries](https://github.com/artokun/openpixelmark/blob/main/BUILD.md) support Windows x64 with the Visual C++ runtime and Apple Silicon on macOS 15+. Other targets, including Linux, use the NumPy implementation. A missing, corrupt or unloadable library on a listed target stops installation.

## What the watermark records

Set the public labels yourself. The nodes cannot infer your model from an image. Replace the defaults with accurate information before sharing.

| Input | Meaning | Default |
| --- | --- | --- |
| `provider` | Public provider name | `Independent` |
| `system` | System used to create or edit the image | `ComfyUI` |
| `version` | System version | `unspecified` |
| `model_id` | Public model name or `owner/model` | `unspecified` |
| `action` | `created` or `altered` | `created` |
| `assistive` | Whether the system is primarily designed as assistive technology | off |

The first four labels share **111 UTF-8 bytes**. Use nonempty, printable, trimmed NFC text. Keep paths, URLs, email addresses, personal data and secrets out of every label. Only `model_id` may contain a single slash between owner and model.

Each marked image gets a new random UUID (`uid`) and UTC marking time (`timestamp`), including repeat runs with the same seed. The ID identifies the record. A BP1 record is public and unsigned. Anyone can copy one. Error correction and a checksum help the reader reject damaged records.

### Image limits

- Supply a nonempty `IMAGE` batch of finite RGB or RGBA values. Each image must measure at least **320 pixels per side** and at most **8,000,000 pixels** in total.
- The nodes clip to the display range and convert to 8-bit channels. The watermark changes RGB and preserves the resulting alpha values. The final PNG path allows **12 MiB per file**, including any metadata and the 96-byte creator proof.
- The codec samples image texture to choose the strength of a repeated pattern across 8×8 blocks. It checks that the marked pixels immediately yield the same record. Fine texture can still be visible. Cropping, resizing, lossy compression, VAE processing or later edits can defeat recovery.
- These nodes handle still images independently. A batch of frames gets separate IDs. For a shared video payload, see the [standalone codec](https://github.com/artokun/openpixelmark#video-frames).

## VAE Decode and existing watermarks

The three nodes work with stock ComfyUI. The [proposed VAE Decode integration](https://github.com/Comfy-Org/ComfyUI/pull/18739) is separate. On a compatible build with this package installed, supported stills get a local BP1 record by default. The proposed decoder uses `Independent`, `ComfyUI`, the installed version and an unspecified model. Choose `altered` when adding a new record to an edit. The decoder preserves any readable BP1 record, even if its action differs. Cached results can reuse an earlier ID and time. These are declarations. The nodes do not classify images.

To supply custom model or provider labels, switch off `embed_provenance` on the earlier VAE Decode and use **Watermark Image** or **Watermark and Sign** after the last edit. An existing readable BP1 record with matching labels is preserved, including its ID and time. An unspecified version or model accepts the existing value. Conflicting labels stop the explicit watermark nodes. For signature only, turn off `watermark`. Detection can miss prior disclosures, especially after edits. Check the final file before sharing.

## Optional creator signing

**Authorize only a private ComfyUI installation you trust.** Anyone who can queue a workflow on that installation, or run code as the same OS user, can upload and sign files as you while access is active. A workflow can set both signing switches. Avoid shared or public servers, untrusted nodes and unfamiliar workflows. For one-off signing, use the [Creators page](https://openpixelmark.com/?view=human#creators) directly in your browser.

1. On the computer running ComfyUI, open **Creators** in your default browser profile. Sign in with Google, choose a public handle and review the attribution consent.
2. Select **Remember this signing key in this browser** before **Create key pair**. By default the key stays in memory in the current tab until sign-out, reload or close. Connected apps require a remembered key. If your key is still in the tab, open **Signing key storage → Remember key in this browser**. A lost key cannot be recovered.
3. As the OS user running ComfyUI, run `python opm_client.py login`. In the same browser profile, check that you initiated the request, the site is `openpixelmark.com`, the client is **OpenPixelMark for ComfyUI** and the callback points to `127.0.0.1` on this machine. Approve within three minutes.
4. Run `python opm_client.py status`. Confirm your handle and UTC expiry before enabling `sign` and `allow_upload`. Inspect each workflow for private information.
5. Run `python opm_client.py logout` when finished. To check or end a grant directly, go to **Creators → Connected apps → Show active connections**. If logout cannot confirm disconnection, check there even if the local session is gone.

Your primary private key stays in the browser and signs the permission. The client uses OAuth authorization code with PKCE and the `creator:sign` scope. OpenPixelMark holds a separate encrypted signing key for the grant. **Anyone holding its bearer token can request signatures for up to one hour without another prompt.** There is no automatic refresh. Disconnecting stops new signatures. Earlier files can still verify until the primary key is revoked or the profile is deleted.

Each signing request uploads the complete encoded PNG to `openpixelmark.com`. The service processes it without saving a copy. The node checks the authorized profile, the returned Ed25519 proof and the exact original bytes before passing the signed PNG to the saver. Signing and authorized verification share a limit of 30 image operations per minute per account. See [API details](https://openpixelmark.com/agents), [privacy](https://openpixelmark.com/privacy) and [terms](https://openpixelmark.com/terms).

The session lives in `~/.openpixelmark/session.json`. Windows uses current-user DPAPI protection. On macOS and Linux the file contains plaintext credentials restricted to the current user. Keep it out of backups and shared folders. If set, `OPENPIXELMARK_TOKEN` overrides the saved session. Unset it before browser login and remove it from the parent process after logout. Never put a token in a workflow, prompt or support report.

## Verify a file

Drop the saved PNG on the [OpenPixelMark checker](https://openpixelmark.com/?view=human) and choose **Check image** to upload it. Guests can check three files per minute per IP address.

- **Watermark** — Compare the recovered labels, UUID and time with the export. To check BP1 offline, install the [standalone CLI](https://github.com/artokun/openpixelmark#try-it-locally) separately and run `python -m bp1 read final.png --recover`.
- **Creator signature** — Check the public handle and delegated key ID. The signature binds the exact file to an authorized account. Re-encoding, stripping metadata or saving a screenshot can invalidate or remove it. Share the original saved bytes.

A verified signature does not prove authorship, ownership or the accuracy of a label. An absent watermark or signature is inconclusive about AI use. This project makes no guarantee of legal compliance or detection after edits.

## Example workflows

In ComfyUI’s **Templates** browser, search for **OpenPixelMark**. Open **Watermark Image** for the standard saver or **Sign and Save** for a final PNG with optional signing. You can also drag either [visual workflow](example_workflows) onto the canvas.

Run the included blue square first. To use your own output, replace the **Empty Image** connection with the last image in your workflow. Update the model and action before sharing. Signing and uploads start off in both examples.

### Queue the examples through the API

[Watermark and save](api_examples/watermark-api.json) and [Final PNG with optional signing](api_examples/sign-and-save-api.json) are ComfyUI API prompts. Both use a 512×512 `EmptyImage`, require no model and keep uploads off. With your local ComfyUI running, execute this Python snippet in the node directory to queue both examples.

```python
import json
from pathlib import Path
from urllib.request import Request, urlopen

for filename in ("watermark-api.json", "sign-and-save-api.json"):
    graph = json.loads((Path("api_examples") / filename).read_text(encoding="utf-8"))
    request = Request(
        "http://127.0.0.1:8188/api/prompt",
        data=json.dumps({"prompt": graph}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=10) as response:
        print(filename, json.load(response)["prompt_id"])
```

Look in `output/OpenPixelMark/` for `Watermark_…png` and `Final_…png`. To try signing after authorization, set `sign` and `allow_upload` to `true` on node `2` of `sign-and-save-api.json` only. Recheck the saved file with the checker.

## Tests

From a Git checkout with ComfyUI’s dependencies installed, run the offline unit suite from the node directory.

```sh
python -m unittest discover -s tests -v
```

For an end-to-end CPU test with a standard ComfyUI checkout, run `PYTHONPATH=../.. python tests/comfy_smoke.py` on macOS or Linux. The test runs both prompts through ComfyUI, checks fresh BP1 records in saved files and verifies exact-byte saving with a temporary Ed25519 key and a simulated signing service. It uses no real account.

## License

[GNU General Public License version 3](LICENSE) (`GPL-3.0-only`). The [standalone codec](https://github.com/artokun/openpixelmark) is also GPL-3.0-only. The Blood runtime carries its [MIT notice](https://github.com/artokun/openpixelmark/blob/main/bp1/native/BLOOD-LICENSE).
