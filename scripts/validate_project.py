import hashlib
import json
from pathlib import Path, PurePosixPath
from graph_contract import topology
from workflow_export import stages

root = Path(__file__).resolve().parents[1]

def read(relative):
    return json.loads((root/relative).read_bytes())

raw = (root/"workflows/Original.json").read_bytes()
audit = read("manifest/graph-audit.json")["Original"]
assert hashlib.sha256(raw).hexdigest() == audit["sha256"]
assert "workflows/Original.json -text" in (root/".gitattributes").read_text()
graph = json.loads(raw)
scopes = list(stages(graph))
assert (len(graph["nodes"]), len(graph["links"]), len(scopes)-1, sum(len(g["nodes"]) for g in scopes[1:])) == (42, 56, 5, 55)
topology(graph)
nodes = read("manifest/nodes.json")
assert {(g.get("name","root"), n["id"],n["type"],n["mode"]) for g in scopes for n in g["nodes"]} == {
    (n["scope"],n["id"],n["type"],n["mode"]) for n in nodes
}
assert len(nodes) == 97
by_id = {n["id"]:n for g in scopes for n in g["nodes"]}
assert not any("lora" in w for w in by_id[358]["widgets_values"] if isinstance(w,dict))
assets = read("manifest/assets.lock.json")
assert len(assets) == len({a["destination"] for a in assets}) == 18
for a in assets:
    dest=PurePosixPath(a["destination"])
    assert not dest.is_absolute() and ".." not in dest.parts
    assert len(bytes.fromhex(a["sha256"])) == 32 and a["bytes"]>0
    assert all(url.startswith("https://") for url in a["urls"])
    if a.get("manual_select"):
        assert dest.parts[0]=="loras" and a["nodes"] == [358]
    else:
        assert any(w in (dest.name, "bbox/"+dest.name) for w in by_id[a["nodes"][0]]["widgets_values"] if isinstance(w,str))
packs = read("manifest/packs.json")
assert len(packs) == 9 and {p["name"] for p in packs} == {n["pack"] for n in nodes} - {"ComfyUI"}
assert all(len(bytes.fromhex(p["sha256"])) == 32 for p in packs)
print("Original bytes, 97 graph nodes, nine pinned packs and 18 remote weights verified against manifests.")
