# KREA2 Are You Okay v1.1 on RunPod

This source bundle builds a Linux AMD64 RunPod GPU Pod image. The shipped `workflows/Original.json` is byte-identical to the supplied workflow. All 11 requested fixed LoRAs are installed for manual selection in #358. The saved stack remains empty. The workflow has 42 root nodes, five subgraphs, and 55 nested nodes. The two-pass sampler shares the same official INT8 ConvRot checkpoint. The Wan 2.1 format in the SesquiLSR stage selects its own pinned latent upscaler.

## Build and publish

1. Extract this ZIP. Commit its **contents** to the root of a GitHub repository, including the hidden `.github/workflows/build.yml`, `.gitattributes`, and `.dockerignore` files.
2. Run **AreYouOkay image validation** in GitHub Actions. A push to `main` validates only. To publish after all checks pass, use **Run workflow** and select **publish_candidate**.
3. Download the published-image artifact and copy `image-reference.txt` to the RunPod Container Image field. The artifact and Actions summary also record the exact Linux AMD64 layer sizes and digest. For private GHCR, configure RunPod Registry Auth with a GitHub account and a package-read token, with access to this package.
4. Optional GitHub settings: leave the Actions variables `BUILD_RUNNER`, `BASELINE_IMAGE`, and `DOCKERHUB_IMAGE` blank for default settings. `BASELINE_IMAGE` compares against a previously published digest in the same GHCR repo. For a Docker Hub mirror set `DOCKERHUB_IMAGE` to `namespace/repository` and set Actions secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. The publish job verifies the mirror's digest.

The browser gate boots the pinned editor in CPU mode with filename-only model fixtures. It checks authentication, fully initialized editor state, graph import and tab selection, required class registration, compiled prompt, and a second import of the exported workflow in a fresh browser context. CI records the first failed stage, relevant browser diagnostics, and the preceding build log. CPU CI does not render an image or benchmark RunPod.

## RunPod template settings

| Field | Value |
|---|---|
| Type | GPU Pod |
| Container image | The complete `ghcr.io/OWNER/krea2-areyouokay@sha256:...` line from `image-reference.txt` |
| Registry auth | Required for a private image. Leave blank for a public image. |
| GPU | One RTX 4090, 24 GB VRAM, on a host with CUDA 13-compatible NVIDIA driver |
| Container disk | **80 GB**. The size and time budget below assumes this setting. |
| Volume disk | **0 GB** |
| Network volume | None |
| Container start command | Leave blank to use the image entrypoint |
| HTTP services | `8188` (ComfyUI), `8888` (JupyterLab) |
| TCP/UDP | Leave blank/off |

| RunPod environment key | Value |
|---|---|
| `JUPYTER_PASSWORD` | Required. Bind a long random RunPod secret, for example `{{ RUNPOD_SECRET_AYO_JUPYTER }}`. The image passes this value to Jupyter Server as its login token. |
| `COMFYUI_PASSWORD` | Required under the default protected mode. Bind a distinct random secret, for example `{{ RUNPOD_SECRET_AYO_COMFY }}`. The browser username is `admin`. |
| `CIVITAI_TOKEN` | Required for the full stack. Bind your Civitai token, for example `{{ RUNPOD_SECRET_CivitaiAPI }}`. Some files returned HTTP 401 without it. |
| `MODEL_DOWNLOAD_WORKERS` | `19` or leave blank for one worker per enabled asset. There are 18 fixed remote files and at most one optional character file. |
| `MODEL_STREAMS_PER_LARGE_FILE` | Leave blank for the full adaptive 2/3/4 schedule. Setting it limits large-file fan-out. |
| `MODEL_MAX_CONNECTIONS` / `MODEL_MAX_CONNECTIONS_PER_ORIGIN` | Leave blank for 32 each. |
| `MODEL_MULTIPART_STAGE` | Leave blank or use `direct`. The optional `pieces` mode requires additional disk for assembly. |
| `MODEL_TRANSFER_TIMEOUT` | Leave blank for 3600 seconds. This is the retry deadline and differs from the 600-second deployment target. |
| `CHARACTER_LORA_URL` | Leave blank to skip. For the optional character use a Hugging Face `/resolve/<revision>/<filename>.safetensors` file URL. |
| `HF_TOKEN` | Leave blank for the public fixed weights. For a private character repo bind a read-scoped RunPod secret, for example `{{ RUNPOD_SECRET_AyoHfRead }}`. |
| `CHARACTER_LORA_FILENAME` / `CHARACTER_LORA_SHA256` | Leave blank for a normal HF file. Filename defaults to the URL basename, with exact size and SHA-256 from HF LFS metadata. |
| `COMFYUI_PUBLIC` | Leave blank or use `0` to retain authentication. `1` deliberately exposes the ComfyUI editor and API at the proxy URL. Jupyter authentication is independent. |

Click the ComfyUI link on the white landing page. JupyterLab may ask for the value of your `JUPYTER_PASSWORD` secret as the Jupyter token. No credentials belong in the ZIP or GitHub repository files.

## Transfer and deployment budget

The transfer plans two pieces above 400 MB through 1 GB, three above 1 GB through 8 GB, and four above 8 GB. The 254 MB Qwen VAE keeps the tested three-range profile. The large checkpoint and encoder write disjoint ranges to a single staging file with durable per-range cursors. Below 50 MB/s per file, the watchdog uses 50 divided by the count of remaining pieces as the per-piece threshold. After a sustained 25-second shortfall it reconnects only the slow piece from the next unwritten byte. Earlier EOF, socket timeouts, and dropped connections also retry from that byte. Five-second progress includes each active file's received/total MB and interval MB/s. A reconnect requires exact HTTP 206 and matching Content-Range. An incompatible source cannot append to a partial file. Final byte count, SHA-256 and the safetensors header (where applicable) must pass before the file is exposed. Faster throughput depends on the selected host and provider. [HTTP Semantics range handling](https://www.rfc-editor.org/rfc/rfc9110.html#name-range-requests)

The stable CUDA and PyTorch inputs are placed before changing project inputs. PyTorch files are divided among four layers and reassembly is checked byte for byte. The publisher uses gzip level 9 for new layers and preserves inherited compression. RunPod's host pulls and unpacks the image before the entrypoint starts. Actual pull concurrency, layer application and cache hits are host factors. The layers are structured to allow independent blob pulls. Check RunPod **System** for actual pull and extraction progress and **Container** for the model progress and `TEMPLATE READY (inside Pod)`. Verify both public links after that marker. [Docker image pull behavior](https://docs.docker.com/reference/cli/docker/image/pull/)

Fixed remote weights require **23.099 GB**. The bundled SesquiLSR weight is **0.012 GB** within the image. Model-side peak with default direct staging is approximately **25.576 GB** before headroom. A 457 MB two-piece character can add up to 0.914 GB at peak, for **26.490 GB** total. Budget separately for expanded image layers, overlay filesystem allowance, and outputs. For planning, allowing 20 GB for image/unpack and 20 GB for outputs and margin fits the 80 GB disk in either case. Those allowances are estimates until CI produces the real image and a cold start measures the host.

A 180-second image pull and unpack plus 30 seconds for final hashing, verification, and proxy readiness leaves 390 seconds for downloads, which requires roughly **59 MB/s aggregate**. The 13.49 GB checkpoint is the likely critical individual file. It needs about **35 MB/s average** over those 390 seconds. The 50 MB/s watchdog is a recovery threshold, so slower hosts can still miss the budget after reconnecting. A paid deployment is needed to measure time from clicking Deploy until both portals and all verified weights are usable.

## Workflow inventory and source proof

Exact original link and selection data are in `manifest/graph-audit.json` and `manifest/nodes.json`. The fixed models and digests are in `manifest/assets.lock.json`. The first three are official Comfy-Org LFS files pinned to a commit. Civitai links and hashes use the exact version and file IDs you supplied. The installer preserves the published filename, so the IDs for InstaFLUENCERS, Verite, and the HearmemanAI LoRA resolve to the names shown below.

| Node | Destination relative to `ComfyUI/models` | Bytes | Source identity |
|---|---|---:|---|
| #393 | `diffusion_models/krea2_turbo_int8_convrot.safetensors` | 13,492,686,496 | [Exact source](https://huggingface.co/Comfy-Org/Krea-2/blob/588feaf955b08b9ac4723eeb751752ab045dba71/diffusion_models/krea2_turbo_int8_convrot.safetensors) |
| #495 | `inpaint/big-lama.pt` | 205,669,692 | [Exact source](https://api.github.com/repos/Sanster/models/releases/tags/add_big_lama) |
| #358 (manual) | `loras/Detailer-KREA2.safetensors` | 11,524,152 | [Exact source](https://civitai.red/api/v1/model-versions/3068874) |
| #358 (manual) | `loras/ITAInFLUENCERS_2.safetensors` | 457,112,056 | [Exact source](https://civitai.red/api/v1/model-versions/3439425) |
| #358 (manual) | `loras/RealismSlider-v1.safetensors` | 6,719,408 | [Exact source](https://civitai.red/api/v1/model-versions/3132956) |
| #358 (manual) | `loras/RealisticSnapshotKrea2V2.safetensors` | 1,562,410,304 | [Exact source](https://civitai.red/api/v1/model-versions/3371723) |
| #358 (manual) | `loras/SeedraAI REAL - Natural Photography V2.safetensors` | 234,680,592 | [Exact source](https://civitai.red/api/v1/model-versions/3470538) |
| #358 (manual) | `loras/SummerVibesHM_krea2_epoch8.safetensors` | 228,587,200 | [Exact source](https://civitai.red/api/v1/model-versions/3065628) |
| #358 (manual) | `loras/Verite_realism.safetensors` | 457,111,960 | [Exact source](https://civitai.red/api/v1/model-versions/3431552) |
| #358 (manual) | `loras/candid_snap_krea2_v2.safetensors` | 234,702,976 | [Exact source](https://civitai.red/api/v1/model-versions/3371956) |
| #358 (manual) | `loras/instagram_aesthetic_krea2.safetensors` | 228,588,904 | [Exact source](https://civitai.red/api/v1/model-versions/3220669) |
| #358 (manual) | `loras/krea-smartphone-photo-slider.safetensors` | 28,627,768 | [Exact source](https://civitai.red/api/v1/model-versions/3151907) |
| #358 (manual) | `loras/skindetails_krea2_loraholic.safetensors` | 7,203,000 | [Exact source](https://civitai.red/api/v1/model-versions/3097834) |
| #462 | `sams/sam_vit_b_01ec64.pth` | 375,042,383 | [Exact source](https://dl.fbaipublicfiles.com/segment_anything/sam_vit_b_01ec64.pth) |
| #365 | `text_encoders/qwen3vl_4b_fp8_scaled.safetensors` | 5,242,467,968 | [Exact source](https://huggingface.co/Comfy-Org/Krea-2/blob/588feaf955b08b9ac4723eeb751752ab045dba71/text_encoders/qwen3vl_4b_fp8_scaled.safetensors) |
| #463 | `ultralytics/bbox/face_yolov8m.pt` | 52,026,019 | [Exact source](https://huggingface.co/Bingsu/adetailer/blob/53cc19de382014514d9d4038601d261a7faa9b7b/face_yolov8m.pt) |
| #366 | `upscale_models/1x-ITF-SkinDiffDetail-Lite-v1.pth` | 20,099,337 | [Exact source](https://huggingface.co/timothy692/1x-ITF-SkinDiffDetail-Lite-v1/blob/c5b4f4c21c62eb0819c9e3fd0f2ea15c343c3754/1x-ITF-SkinDiffDetail-Lite-v1.pth) |
| #364 | `vae/qwen_image_vae.safetensors` | 253,806,246 | [Exact source](https://huggingface.co/Comfy-Org/Krea-2/blob/588feaf955b08b9ac4723eeb751752ab045dba71/vae/qwen_image_vae.safetensors) |

The active #643 upscaler is `custom_nodes/SesquiLSR/models/upscaler_Wan21.safetensors` (12,373,048 bytes), carried in the hash-pinned pack. Face detailer weights (#462/#463), LaMa (#495), and the CRT pixel upscaler (#366) ship with the template even though their saved controls are off. The SkinDiffDetail publisher lists its license as [CC BY-NC-SA 4.0 on OpenModelDB](https://openmodeldb.info/models/1x-ITF-SkinDiffDetail-Lite-v1).

| Custom node pack | Source selection |
|---|---|
| CRT-Nodes | [2.5.3](https://cdn.comfy.org/crt/crt-nodes/2.5.3/node.zip) |
| ComfyUI-Image-Saver | [1.19.0](https://cdn.comfy.org/alexopus/comfyui-image-saver/1.19.0/node.zip) |
| ComfyUI-Impact-Pack | [429d0159ad429e64d2b3916e6e7be9c22d025c3c](https://codeload.github.com/ltdrdata/ComfyUI-Impact-Pack/zip/429d0159ad429e64d2b3916e6e7be9c22d025c3c) |
| ComfyUI-Impact-Subpack | [31b729aaa8d5e5c183e2d5b942064a204eec2d34](https://codeload.github.com/ltdrdata/ComfyUI-Impact-Subpack/zip/31b729aaa8d5e5c183e2d5b942064a204eec2d34) |
| ComfyUI-Krea2-Enhancer | [20dd940569107dde1deb5a9a796c528ff6e78b6f](https://codeload.github.com/K3nt3L/ComfyUI-Krea2-Enhancer/zip/20dd940569107dde1deb5a9a796c528ff6e78b6f) |
| RES4LYF | [119679d8d8d26e6db52757e705488abb6399d7d4](https://codeload.github.com/ClownsharkBatwing/RES4LYF/zip/119679d8d8d26e6db52757e705488abb6399d7d4) |
| SesquiLSR | [821e6db7412089f2a5c0a106c42d3c1a396b9515](https://codeload.github.com/LoganBooker/SesquiLSR/zip/821e6db7412089f2a5c0a106c42d3c1a396b9515) |
| comfyui-inpaint-nodes | [1.5.0](https://cdn.comfy.org/acly/comfyui-inpaint-nodes/1.5.0/node.zip) |
| rgthree-comfy | [d7297b42f0fa78bec1c0411478f887423c249502](https://codeload.github.com/rgthree/rgthree-comfy/zip/d7297b42f0fa78bec1c0411478f887423c249502) |

Impact Subpack and Acly Inpaint use the listed available pins. Comfy Registry's recorded `0.1.2` URLs returned 404. CRT uses the exact registry 2.5.3 implementations and their editor JavaScript for the timer and post-process nodes. Its package registration is restricted to those two nodes, avoiding unrelated LLM, audio and video dependencies. SAM2 installs via the upstream `sam-2` distribution name at a full commit, keeps the `sam2` import, and compiles no optional CUDA extension for this workflow's SAM1 selector. `pip check` and the image test check dependency consistency and the single OpenCV provider.

When a model fails, both services stay up for troubleshooting and the workflow remains incomplete. For a Civitai 401, verify the secret is set and the account has access to the specific file version. For range rejection, supply a source with the exact byte count, verified SHA-256, and working nonzero Range support. Accepted source files are never substituted based on the filename.

## Browser compatibility and layer contents

A clean container has no cached preview for the saved PreviewBridge #581 placeholder. The pinned Impact Pack originally returned HTTP 400 for that placeholder. The source-guarded adapter returns HTTP 204 only for a missing placeholder shaped like the pack's own numeric empty ID. Existing cached IDs still return their original metadata and other invalid IDs still fail. The editor already shows an empty preview for a lookup without image metadata. [Impact Pack route](https://github.com/ltdrdata/ComfyUI-Impact-Pack/blob/429d0159ad429e64d2b3916e6e7be9c22d025c3c/modules/impact/impact_server.py#L306) · [Editor preview handling](https://github.com/ltdrdata/ComfyUI-Impact-Pack/blob/429d0159ad429e64d2b3916e6e7be9c22d025c3c/js/impact-image-util.js#L62)

The RES4LYF archive is verified in full before extraction. Its example workflow and image directories are excluded from the final image. The sampler implementation and its web assets are retained.

## Local validation

On Windows with CPU ComfyUI and Chromium, all workflow backend classes registered; every model dropdown showed its fixture filename; the authenticated editor and WebSocket opened; and both import and fresh-context reopen passed with the same compiled prompt. Static workflow and GitHub Actions validation, exact bundle identity checks, and downloader and release-gate tests also passed. The local environment used a PyAV import fixture for unrelated video paths. Linux Docker CI, authenticated Civitai byte probes for the seven restricted files, GPU inference and cold Pod timing remain to be verified in their respective environments.

## Reopen repair for frontend 1.61.13

The GitHub Actions run reached the browser and loaded the original workflow. The round-trip then failed when reopening the editor export. The original omits the empty `floatingLinks` field and the frontend export writes it as `null`. The clean frontend reproduces `TypeError: Cannot read properties of null (reading 'map')` in `collectReservedLinkIds` on that export. The previous local fixture already had a corrected LiteGraph bundle, which masked the missing Docker build step. [Failed CI artifact](https://github.com/angoorr/AreYouOkay1.1-Krea2/actions/runs/49555152463/artifacts/16887617664) · [Upstream call site](https://github.com/Comfy-Org/ComfyUI_frontend/blob/v1.61.13/src/lib/litegraph/src/LGraph.ts) · [Upstream link ID allocator](https://github.com/Comfy-Org/ComfyUI_frontend/blob/v1.61.13/src/lib/litegraph/src/idAllocation.ts#L59-L70)

The Dockerfile applies the verified compatibility patch to its installed frontend. It accepts only the pinned version, exact unmodified asset hash, and one matching call site. At that site the allocator treats absent or null floating links as an empty array and processes real arrays normally. CI verifies the SHA-256 of the asset served through the authenticated editor before running the original and reopened-workflow checks. A failed import still blocks release and the evidence records sanitized JavaScript exception signatures and local bundle frames.

For an existing repository, upload the updated `Dockerfile`, new `scripts/patch_frontend.py`, and updated `scripts/preflight.py` and `scripts/test_release_gate.py`. The README documents the repair. The existing `.github/workflows/build.yml` can stay in place.
