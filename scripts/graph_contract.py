
"""AreYouOkay graph invariants shared by static validation and CPU browser evidence."""
from collections import defaultdict, deque
from workflow_export import stages

BUNDLE_SHA256 = "b6f9a241e34fe407a2b57f549bb5bed41b973f930ed3e61603083835b3385f72"


def topology(workflow):
    result = {}
    for scope in stages(workflow):
        graph_id = scope.get("id", "root") if scope is not workflow else "root"
        assert graph_id not in result
        nodes = {str(node["id"]):node for node in scope["nodes"]}
        assert len(nodes) == len(scope["nodes"])
        boundaries = {}
        if scope is not workflow:
            boundaries = {str(scope["inputNode"]["id"]): {"outputs":scope["inputs"]},
                          str(scope["outputNode"]["id"]): {"inputs":scope["outputs"]}}
        ports = {**nodes,**boundaries}
        edges = {}
        successors = defaultdict(list)
        incoming = dict.fromkeys(ports,0)
        for raw in scope["links"]:
            x=raw if isinstance(raw,list) else [raw[k] for k in ("id","origin_id","origin_slot","target_id","target_slot","type")]
            id,a,i,b,j,kind=x
            a,b=str(a),str(b)
            output,input_ = ports[a]["outputs"][i],ports[b]["inputs"][j]
            assert id in (output.get("links") or output.get("linkIds") or []), (graph_id,id,"output")
            assert id==input_.get("link") or id in (input_.get("linkIds") or []), (graph_id,id,"input")
            assert id not in edges
            # Use port names in addition to the link identity. The pinned serializer can compact
            # unconnected widget sockets without changing the active named ports.
            edges[id]=(a,output["name"],b,input_["name"],kind)
            successors[a].append(b)
            incoming[b]+=1
        queue=deque(a for a in incoming if not incoming[a])
        seen=0
        while queue:
            seen+=1
            for b in successors[queue.popleft()]:
                incoming[b]-=1
                if incoming[b]==0: queue.append(b)
        assert seen == len(ports), graph_id
        result[graph_id]=({id: (n["type"],n["mode"]) for id,n in nodes.items()},edges)
    return result


def check_presentation(source, actual):
    observed = {str(n["id"]):n for n in actual}
    assert len(observed) == len(source["nodes"]) == len(actual)
    for node in source["nodes"]:
        live = observed[str(node["id"])]
        assert live["pos"] == node["pos"], (node["id"], "position")
        assert live["size"][0] >= node["size"][0] - 0.01, (node["id"], "width")


def check_prompt(source, compiled):
    original = {n["id"]:n for n in source["nodes"]}
    for node_id, field in ((393,"unet_name"),(365,"clip_name"),(364,"vae_name")):
        assert compiled[str(node_id)]["inputs"][field] == original[node_id]["widgets_values"][0]
    assert compiled["365"]["inputs"]["type"] == "krea2"
    assert compiled["393"]["inputs"]["weight_dtype"] == "default"
    assert not any(k.startswith("lora_") for k in compiled["358"]["inputs"])
    assert sum(n["class_type"] == "ClownsharKSampler_Beta" for n in compiled.values()) == 2
    assert sum(n["class_type"] == "SesquiLatentUpscale" for n in compiled.values()) == 1


def representation_differences(source, actual):
    try:
        assert topology(source) == topology(actual), "Saved graph nodes, modes or named links changed"
        scopes = {"root" if g is actual else g["id"]:g for g in stages(actual)}
        for scope in stages(source):
            observed = {n["id"]:n for n in scopes["root" if scope is source else scope["id"]]["nodes"]}
            for node in scope["nodes"]:
                if node["id"] in {358,364,365,393,414,462,463,495,589,593,594,597,643}:
                    assert observed[node["id"]].get("widgets_values",[]) == node.get("widgets_values",[]), (node["id"], "saved widgets")
    except (AssertionError,KeyError,IndexError,TypeError,ValueError) as error:
        return [{"path":"workflow.graph","change":"contract failure","detail":str(error)}]
    return []
