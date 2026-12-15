# syntax=docker/dockerfile:1.7
FROM scratch AS project-files
COPY workflows/ /opt/ComfyUI/user/default/workflows/
COPY manifest/ /usr/local/share/runpod/
COPY scripts/ /usr/local/lib/areyouokay/
COPY scripts/jupyter_entry.py /opt/jupyter/lib/python3.12/site-packages/jupyter_entry.py

FROM caddy:2.10.2-alpine@sha256:d8c17a862962def15cde69863a3a463f25a2664942eafd7bdbf050e9c3116b83 AS gateway
FROM nvidia/cuda:13.0.3-base-ubuntu24.04@sha256:97d085a7423ee18ec483a2878b9be2c976dc4ba908aef96518beb00e1899dcc4 AS system
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    PATH=/opt/venv/bin:$PATH COMFYUI_ROOT=/opt/ComfyUI YOLO_AUTOINSTALL=false
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3 python3-venv python3-dev gcc g++ libgomp1 libgl1 libglib2.0-0 libsndfile1 libsm6 libxext6 libxrender1 && rm -rf /var/lib/apt/lists/*
FROM system AS wheels
RUN --mount=type=bind,source=scripts/split_runtime.py,target=/tmp/split_runtime.py \
    python3 -m venv /opt/venv && pip install --no-compile --index-url https://download.pytorch.org/whl/cu130 'torch==2.9.1' 'torchvision==0.24.1' 'torchaudio==2.9.1' \
    && cd /opt/venv && find . -type f -print0 | sort -z | xargs -0 sha256sum > /runtime.SHA256 \
    && find . -printf '%P|%y|%m|%l\n' | sort > /runtime.layout && /usr/bin/python3 /tmp/split_runtime.py
FROM system AS runtime
COPY --from=wheels /opt/venv/ /opt/venv/
COPY --from=wheels /runtime-parts/0/ /opt/venv/
COPY --from=wheels /runtime-parts/1/ /opt/venv/
COPY --from=wheels /runtime-parts/2/ /opt/venv/
RUN --mount=type=bind,from=wheels,source=/runtime.SHA256,target=/tmp/runtime.SHA256 \
    --mount=type=bind,from=wheels,source=/runtime.layout,target=/tmp/runtime.layout \
    cd /opt/venv && find . -printf '%P|%y|%m|%l\n' | sort | diff - /tmp/runtime.layout && sha256sum --quiet -c /tmp/runtime.SHA256
WORKDIR /opt/ComfyUI
RUN git init -q && git fetch --depth=1 https://github.com/Comfy-Org/ComfyUI.git 914894e84ba3cf23011d29307f9b5b9c28f9768b \
    && git checkout --detach FETCH_HEAD && rm -rf .git \
    && printf 'torch==2.9.1\ntorchvision==0.24.1\ntorchaudio==2.9.1\nopencv-python-headless<0\nopencv-contrib-python<0\nopencv-contrib-python-headless<0\n' >/tmp/cuda-constraints \
    && pip install --no-compile -c /tmp/cuda-constraints -r requirements.txt && pip check \
    && python -c 'import torch, torchvision, spandrel, transformers, PIL, safetensors; assert torch.version.cuda == "13.0"'
RUN --mount=type=bind,source=scripts/install_packs.py,target=/tmp/install_packs.py \
    --mount=type=bind,source=manifest/packs.json,target=/tmp/packs.json \
    --mount=type=bind,source=manifest/bundled-weights.json,target=/tmp/bundled-weights.json \
    --mount=type=bind,source=scripts/check_pack_runtime.py,target=/tmp/check_pack_runtime.py \
    python /tmp/install_packs.py \
    && pip install --no-compile -c /tmp/cuda-constraints -r /tmp/pack-requirements.txt setuptools wheel \
    && SAM2_BUILD_CUDA=0 SAM2_BUILD_ALLOW_ERRORS=0 pip install --no-compile --no-build-isolation -c /tmp/cuda-constraints "sam-2 @ git+https://github.com/facebookresearch/sam2@2b90b9f5ceec907a1c18123530e92e794ad901a4" \
    && pip check \
    && python /tmp/check_pack_runtime.py
RUN --mount=type=bind,source=scripts/patch_frontend.py,target=/tmp/patch_frontend.py python /tmp/patch_frontend.py
RUN python3 -m venv /opt/jupyter && /opt/jupyter/bin/pip install --no-compile jupyterlab==4.6.5 jupyter-server==2.21.1 && /opt/jupyter/bin/pip check
COPY --from=gateway /usr/bin/caddy /usr/local/bin/caddy
COPY --from=project-files / /
EXPOSE 8188 8888
ENTRYPOINT ["/opt/venv/bin/python","/usr/local/lib/areyouokay/start_services.py"]
FROM runtime AS browser
RUN pip install playwright==1.56.0 && playwright install --with-deps chromium
ARG PREFLIGHT_RUN=local
RUN mkdir /evidence && python /usr/local/lib/areyouokay/preflight.py /evidence "$PREFLIGHT_RUN"
FROM scratch AS evidence
COPY --from=browser /evidence/ /
FROM browser AS checked
RUN python /usr/local/lib/areyouokay/require_preflight.py /evidence "$PREFLIGHT_RUN" \
    && mkdir /release \
    && cp /evidence/result.json /release/preflight-result.json \
    && cp /evidence/api-smoke.json /release/api-smoke.json
FROM runtime AS production
COPY --from=checked /release/ /usr/local/share/runpod/
