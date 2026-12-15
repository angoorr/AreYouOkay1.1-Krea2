from pathlib import Path
import hashlib
import json

def identity():
    paths = [Path("/opt/ComfyUI/user/default/workflows") / name for name in ("Original.json",)]
    for root in (Path("/usr/local/lib/areyouokay"), Path("/usr/local/share/runpod")):
        paths.extend(f for f in root.rglob("*") if f.is_file() and f.name not in {"preflight-result.json", "api-smoke.json"} and f.suffix in (".py",".json"))
    return hashlib.sha256(json.dumps({str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)},sort_keys=True).encode()).hexdigest()

