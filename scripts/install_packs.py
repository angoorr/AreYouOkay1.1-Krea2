"""Install the exact pinned node archives and collect their audited requirements."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import tomllib
from urllib.request import urlopen
from zipfile import ZipFile

from packaging.requirements import Requirement

ROOT = Path("/opt/ComfyUI/custom_nodes")


def get_archive(pack):
    with urlopen(pack["url"], timeout=90) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != pack["sha256"]:
        raise ValueError(f"{pack['name']}: node archive checksum mismatch")
    return data


def verify_bundled_weights(root, models):
    for model in models:
        path = root.parent / model["destination"]
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.stat().st_size != model["bytes"] or digest != model["sha256"]:
            raise ValueError(f"Bundled weight verification failed: {path.name}")


def install_packs(packs, root=ROOT, archive=get_archive):
    requirements = set()
    for pack in packs:
        target = root / pack["name"]
        with ZipFile(io.BytesIO(archive(pack))) as zip_file:
            for member in zip_file.infolist():
                parts = PurePosixPath(member.filename).parts
                if not parts or any(p in ("/","..") or ":" in p or chr(92) in p for p in parts):
                    raise ValueError(f"{pack['name']}: unsafe node archive path")
                parts = parts[1:] if pack.get("strip_root") else parts
                if not parts or member.is_dir():
                    continue
                if pack["name"] == "RES4LYF" and parts[0] in {"example_workflows", "workflows"}:
                    continue
                path = target.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with zip_file.open(member) as src, path.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
        if not (target/"__init__.py").is_file():
            raise ValueError(f"{pack['name']}: Python node entry point missing")
        if pack["name"] == "CRT-Nodes":
            configure_crt(target)
            continue
        if pack["name"] == "ComfyUI-Impact-Pack":
            configure_impact_preview(target)
        txt = target / "requirements.txt"
        if txt.is_file():
            requirements.update(line.strip() for line in txt.read_text(encoding="utf-8-sig").splitlines()
                                if line.strip() and not line.lstrip().startswith("#"))
        pyproject = target / "pyproject.toml"
        if pyproject.is_file():
            requirements.update(tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"].get("dependencies", []))

    # All audited cv2 consumers in this workflow use standard OpenCV APIs.
    requirements.difference_update({"opencv-python-headless", "git+https://github.com/facebookresearch/sam2",
                                    "sam2 @ git+https://github.com/facebookresearch/sam2"})
    requirements.update({"opencv-python==4.13.0.92", "numpy==2.3.5"})
    for raw in requirements:
        Requirement(raw)
    return sorted(requirements)


def configure_impact_preview(target):
    """Return 204 for an empty PreviewBridge placeholder on a fresh server."""
    path = target / "modules/impact/impact_server.py"
    source = path.read_text(encoding="utf-8")
    anchor = '''            return web.json_response(path_item)

    return web.Response(status=400)


@PromptServer.instance.routes.get("/impact/view/pb_id_image")'''
    if source.count(anchor) != 1:
        raise ValueError("Revalidate preview lookup for the pinned Impact Pack")
    # Look up real cached preview IDs first. The editor already maps a
    # non-200 response to its normal empty-preview state.
    replacement = anchor.replace("    return web.Response(status=400)", '''        if pb_id.startswith("$") and pb_id.endswith("-0") and pb_id[1:-2].isascii() and pb_id[1:-2].isdigit():
            return web.Response(status=204)

    return web.Response(status=400)''', 1)
    path.write_text(source.replace(anchor, replacement), encoding="utf-8")


CRT_ENTRY = '''from .py.Fancy_Timer_Node import FancyTimerNode
from .py.Post_Process_Node import CRTPostProcessNode

NODE_CLASS_MAPPINGS = {
    "FancyTimerNode": FancyTimerNode,
    "CRT Post-Process Suite": CRTPostProcessNode,
}
NODE_DISPLAY_NAME_MAPPINGS = {name: name for name in NODE_CLASS_MAPPINGS}
WEB_DIRECTORY = "./workflow_js"
'''


def configure_crt(target):
    # Register only the two exact 2.5.3 implementations used here. The other
    # CRT nodes need unrelated video/audio/LLM stacks and are not in this graph.
    entry = target / "__init__.py"
    upstream = entry.read_text(encoding="utf-8-sig")
    for source in ("from .py.Fancy_Timer_Node import FancyTimerNode",
                   "from .py.Post_Process_Node import CRTPostProcessNode"):
        if source not in upstream:
            raise ValueError(f"CRT 2.5.3 source layout changed: {source}")
    web = target / "workflow_js"
    web.mkdir()
    for name in ("Fancy_Timer_Node.js", "Post_Process_Suite.js"):
        shutil.copyfile(target/"js"/name, web/name)
    entry.write_text(CRT_ENTRY, encoding="utf-8")


if __name__ == "__main__":
    packs = json.loads(Path("/tmp/packs.json").read_text())
    requirements = install_packs(packs)
    verify_bundled_weights(ROOT, json.loads(Path("/tmp/bundled-weights.json").read_bytes()))
    Path("/tmp/pack-requirements.txt").write_text("\n".join(requirements)+"\n")
