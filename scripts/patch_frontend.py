
"""Guard the frontend 1.61.13 null floating-link round-trip repair."""
import hashlib
from importlib.metadata import distribution
from pathlib import Path

VERSION = "1.61.13"
BUNDLE = "litegraph-z9lPPcqp.js"
ORIGINAL = "ffa032310029b13c328038fbb3bef1da05419c77be72785ed2114a233a6a8275"
PATCHED = "d04bb09ecd87142b8b32596ebfa143bc0bec510681db0f9d463c70c59804fc12"
OLD = b"function collectReservedLinkIds(e,t=[]){return new Set([...t.map(e=>e.id)"
NEW = b"function collectReservedLinkIds(e,t=[]){return new Set([...(t??[]).map(e=>e.id)"


def patch(path: Path):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != ORIGINAL or data.count(OLD) != 1:
        raise SystemExit("Unexpected LiteGraph bundle. Revalidate the AreYouOkay round-trip repair.")
    for suffix in (".br", ".gz"):
        if path.with_name(path.name+suffix).exists():
            raise SystemExit("Compressed LiteGraph asset requires separate validation")
    patched = data.replace(OLD,NEW,1)
    assert hashlib.sha256(patched).hexdigest() == PATCHED
    path.write_bytes(patched)
    print("Patched LiteGraph null floating links",PATCHED,flush=True)


if __name__ == "__main__":
    frontend=distribution("comfyui-frontend-package")
    if frontend.version != VERSION:
        raise SystemExit("Revalidate the AreYouOkay round-trip repair for the installed frontend")
    patch(Path(frontend.locate_file("comfyui_frontend_package/static/assets")) / BUNDLE)

