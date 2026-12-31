"""Isolated V3 multi-label inference on saved scans. Receives no folder ID or class label."""
from pathlib import Path
import hashlib
import io
import json
import sys
if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import numpy as np
import torch
from raman import ml_v2 as v2, ml_multilabel as m, ml_pure_qc as qc

FOLDER=v2.ml_infer.MODELS/"multilabel_v3_0"
PIN="d5b2895d5e9da238ef2e77ebc81eddd895c34060a883300092dea6618397a158"


def checked(path,digest):
    if path.resolve(strict=True)!=path:
        raise ValueError("Unexpected release path")
    content=path.read_bytes()
    if hashlib.sha256(content).hexdigest()!=digest:
        raise ValueError("Multilabel release changed")
    return io.BytesIO(content)


def load_models(folder=FOLDER,pin=PIN):
    spec=json.load(checked(folder/"manifest.json",pin))
    if (spec["version"]!=m.VERSION or tuple(spec["order"])!=m.LABELS or tuple(spec["models"])!=m.NAMES
            or tuple(spec["centers"])!=m.CENTERS or spec["source_points"]!=6000
            or spec["measured_mixture_training_points"]!=0 or spec["grid"]!=[330,3200,2]):
        raise ValueError("Incompatible multilabel release")
    checked(Path(m.__file__),spec["implementation"])
    hashes=spec["sha256"]
    with np.load(checked(folder/"pca_svm.npz",hashes["pca_svm.npz"]),allow_pickle=False) as f:
        models={"pca_svm":dict(f)}
    for name in m.NAMES[1:]:
        file=name+".pt"
        net=m.build(name)
        net.load_state_dict(torch.load(checked(folder/file,hashes[file]),map_location="cpu",weights_only=True),
                            strict=True)
        models[name]=net.eval()
    return models,spec["water"]


def infer(batches,release=None):
    models,gate=load_models() if release is None else release
    rows, valid, stats, idx=[],[],[],[]
    for batch in batches:
        if set(batch)!={"shift_cm_1","dark","points"}:
            raise ValueError("Expected only detector data")
        axis=v2.axis_array(batch["shift_cm_1"])
        cleaned, paired, edges=[],[],[]
        for raw in batch["points"]:
            signal,reason=v2.correct(raw,batch["dark"])
            if signal is not None:
                diff=np.asarray(raw,float)-np.asarray(batch["dark"],float)
                edge=qc.edge_contrast(diff,axis)
                # High 300 ms only. All ordered pairs of 17 training OFF frames
                # had absolute edge contrast <=26 and median |difference| <=112.
                # Apply to both dye heads as well as blank identification.
                center=(axis>=330)&(axis<620)
                if (edge is None or not np.isfinite(edge) or
                        (abs(edge)<qc.MIN_EDGE_COUNTS and np.median(abs(diff[center]))<128.)):
                    rows.append(dict(excluded="dark-like detector response",calls={}))
                    continue
                edges.append(edge)
                cleaned.append(signal)
                paired.append(diff[90:])
                idx.append(len(rows))
            rows.append(dict(excluded=reason or "",calls={}))
        if cleaned:
            aligned=v2.align(cleaned,axis)
            valid.append(aligned)
            stats.append(np.column_stack([qc.observations(aligned,v2.align(paired,axis)),edges]).astype(float))
    if not rows:
        raise ValueError("Empty input")
    if valid:
        aligned=np.concatenate(valid)
        obs=np.concatenate(stats)
        ok=np.isfinite(obs).all(1)&(obs[:,5]>1.e-9)&(obs[:,0]>1.e-9)
        for j,i in enumerate(idx):
            if not ok[j]:
                rows[i]["excluded"]="invalid signal statistics"
        if ok.any():
            x=m.transform(m.profiles(aligned[ok]))
            blank=m.blank_pass(obs[ok],gate)
            for name,model in models.items():
                scores=m.margins(name,model,x)
                for i,(a,b),water in zip(np.asarray(idx)[ok],scores,blank,strict=True):
                    label=m.identify(a>0,b>0,water)
                    rows[i]["calls"][name]=dict(r6g=float(a),mb=float(b),result=label,
                        reason="no dye and failed water QC" if label=="Unknown" else "")
    for row in rows:
        if row["excluded"]:
            row["calls"]={name:dict(r6g=None,mb=None,result="Unknown",reason=row["excluded"]) for name in m.NAMES}
    return dict(version=m.VERSION,rows=rows)


if __name__=="__main__":
    if sys.argv[1:]!=[m.VERSION]:
        raise SystemExit("Expected the V3 inference version")
    torch.set_num_threads(3)
    json.dump(infer(json.load(sys.stdin)),sys.stdout,allow_nan=False)

