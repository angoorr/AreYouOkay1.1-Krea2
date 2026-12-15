import json
from pathlib import Path
import subprocess
import sys
from evidence import identity

result=json.loads(Path("/usr/local/share/runpod/preflight-result.json").read_text())
assert result["status"]=="PASS" and result["run"]==sys.argv[1] and result["inputs"]==identity()
assert not Path("/evidence").exists()
assert not list(Path("/opt/ComfyUI/models").rglob("*.safetensors"))
assert not list(Path("/opt/ComfyUI/models").rglob("*.pth"))
assert not list(Path("/opt/ComfyUI/models").rglob("*.pt"))
subprocess.run([sys.executable,"-m","pip","check"],check=True)
import torch, spandrel
assert torch.version.cuda=="13.0"
