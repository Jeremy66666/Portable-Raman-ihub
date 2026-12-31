"""Read the frozen pure library only. No paths from a selection or a test set."""
import csv
from hashlib import sha256
from pathlib import Path
import sys
import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = Path("D:/Portable Raman")
sys.path[:0] = [str(HERE), str(ROOT/"iHub_Raman")]
from raman import ml_pure as pure, ml_v2, ml_pure_qc as qc

SPLIT = ROOT/"Machine_Learning/experiments/pure_300ms_v2_2_20261228/run_01/split.csv"
DIGEST = "799034c0331067ada76de8dafbc5465cc49bc04821eb398d70d1a9ea650bdfe8"


def read_database():
    if sha256(SPLIT.read_bytes()).hexdigest()!=DIGEST:
        raise ValueError("Frozen split mismatch")
    with SPLIT.open(encoding="utf-8-sig",newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows)!=6000 or set(q["session"] for q in rows)!=set(pure.TRAINING_GRIDS):
        raise ValueError("Expected 15 pure grids")
    all_rows, qcdata, seen, source, scans = [], [], set(), {}, []
    for i in range(0,len(rows),400):
        batch = rows[i:i+400]
        first = batch[0]
        label,name,split = first["label"],first["session"],first["split"]
        if label not in pure.LABELS or name in scans or name not in pure.TRAINING_GRIDS[pure.LABELS.index(label)::3]:
            raise ValueError("Unexpected input label")
        path = ROOT/"Data_Base"/label/name
        if path.resolve(strict=True)!=path:
            raise ValueError("Data_Base must be local")
        scans.append(name)
        frames = pure.ml.read_frames(path.parent,name,v2=True)
        if not frames["calibrated"] or len(frames["points"])!=400:
            raise ValueError("Missing calibration or incomplete training grid")
        axis = ml_v2.axis_array(frames["shift_cm_1"])
        clean,sub,edges = [],[],[]
        for r,(raw,dark,meta) in zip(batch,pure.ml.paired_points(frames),strict=True):
            key = sha256(np.asarray(raw,dtype="<u2").tobytes()).hexdigest()
            if (r["session"]!=name or r["label"]!=label or r["split"]!=split or
                source.setdefault(r["source_session"],split)!=split or
                key!=r["counts_sha256"] or key in seen or meta["power"]!="HIGH" or
                meta["integration_ms"]!=300 or meta["xy_index"]!=int(r["point"])):
                raise ValueError("Training source or group identity mismatch")
            seen.add(key)
            a,reason = ml_v2.correct(raw,dark)
            if reason or a is None:
                raise ValueError(f"Detector QC failed in {name} at point {r['point']}")
            clean.append(a)
            paired=np.asarray(raw,float)-np.asarray(dark,float)
            edges.append(qc.edge_contrast(paired,axis))
            sub.append(paired[90:])
        x=ml_v2.align(clean,axis)
        all_rows.append(x)
        qcdata.append(np.column_stack([qc.observations(x,ml_v2.align(sub,axis)),edges]))
        print("Read",name,split,flush=True)
    return dict(x=np.concatenate(all_rows),obs=np.concatenate(qcdata),
                groups=np.array([q["session"] for q in rows]),
                labels=np.array([pure.LABELS.index(q["label"]) for q in rows]),
                split=np.array([q["split"] for q in rows]), digest=np.array(DIGEST))


if __name__=="__main__":
    data=read_database()
    from scipy.ndimage import gaussian_filter1d
    from scipy.signal import find_peaks
    for i,name in enumerate(pure.LABELS):
        select=(data["labels"]==i)&(data["split"]=="train")
        x=data["x"][select]
        delta=np.diff(x[:,(ml_v2.GRID>=1000)&(ml_v2.GRID<=1800)])
        s=np.maximum(1.,np.median(abs(delta-np.median(delta,axis=1,keepdims=True)),axis=1)/.95387)
        x=(x-gaussian_filter1d(x,10,axis=1))/s[:,None]
        med=np.median(x,axis=0)
        ix,stats=find_peaks(gaussian_filter1d(med,1),prominence=.1)
        print(name,"edge",np.percentile(data["obs"][select,-1],[0,1,50,99,100]),"noise",np.percentile(s,[5,50,95]))
        print([(int(ml_v2.GRID[j]),round(float(med[j]),2)) for j in ix[np.argsort(stats["prominences"])[::-1][:15]]])
        print("bands",np.round(np.percentile(x[:,np.searchsorted(ml_v2.GRID,[612,1366,1514,1656,1404,1628])],[10,50,90],axis=0),2))
    with (HERE/"pure_cache.npz").open("xb") as file:
        np.savez(file,**data)

