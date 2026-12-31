"""Independent multi-label analyses with one result panel per classifier."""
from pathlib import Path
import json
import hashlib
from make_ml_workflow import document, BROKER_ID, local_session, _id, deepcopy
from raman.ml_scan_report import MIX_SCANS

NAME="07 Raman Multi-label Analysis"


def campaign(meta):
    doc=document(BROKER_ID,meta,analysis=True)
    doc.update(name=NAME, description="Select a completed High 300 ms scan in input_data. Keep Multi-label mode. "
               "Each model tests R6G and MB independently. No fitting, device actions or uploads.")
    group,=doc["task_groups"]
    source,*nodes=group["tasks"]
    models=nodes[:3]
    assert [n["operation_id"] for n in models]==["analysis_pca_svm","analysis_cnn","analysis_transformer"]
    source["manual_input_values"]={"session_id":MIX_SCANS[2],"analysis_mode":"Multi-label"}
    source["ui_position"]={"x":48,"y":522}
    template=next(e for e in group["ui_edges"] if e["target"]==nodes[3]["id"])
    edges=[e for e in group["ui_edges"] if e["target"] in {n["id"] for n in models}]
    outputs=[]
    for i,(node,title) in enumerate(zip(models,["PCA-SVM","CNN","Transformer"],strict=True)):
        y=40+i*485
        node["ui_position"]={"x":560,"y":y}
        panel=deepcopy(nodes[3])
        panel.update(id=_id(),task_dependencies=[node["id"]],ui_position={"x":1100,"y":y})
        values=panel["manual_input_values"]
        values["__visualization_name"]=title+" | R6G and MB"
        values["__visualization_config"]["input_mappings"]["text"]["sourceNodeId"]=node["id"]
        edge=deepcopy(template)
        edge.update(id=_id(),source=node["id"],target=panel["id"])
        edges.append(edge)
        outputs.append(panel)
    group.update(tasks=[source,*models,*outputs],ui_edges=edges)
    return doc


if __name__=="__main__":
    with local_session() as hub:
        obj=campaign(hub.capabilities()["Machine_Learning"])
    raw=json.dumps(obj,indent=2,allow_nan=False,ensure_ascii=False).encode("utf-8")
    target=Path(__file__).resolve().parent/"portable_Raman_campaigns"/(NAME+".icmp")
    with target.open("xb") as out:
        out.write(raw)
    print(obj["id"],hashlib.sha256(raw).hexdigest())

