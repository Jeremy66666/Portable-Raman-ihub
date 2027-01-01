"""Multi-label results. Only text and a handle travel over the broker."""
from collections import Counter
from math import isfinite
from pathlib import Path

from . import ml_pure as pure
from .ml_scan_report import ScanReport

VERSION = "multilabel-v3.0"
ADAPTED_VERSION = "adapted-multilabel-v1"
ADAPTED_MODELS = ("pca_svm", "deepcnn", "ramanformer")
CATEGORIES = ("R6G only","MB only","R6G + MB","DI Water","Unknown")


def summary(rows,key):
    n=len(rows)
    counts=Counter(r[key+"_result"] for r in rows)
    if not n or not set(counts)<=set(CATEGORIES):
        raise ValueError("Expected five exhaustive result categories.")
    r=counts["R6G only"]+counts["R6G + MB"]
    b=counts["MB only"]+counts["R6G + MB"]
    return "\n".join(["Raman Analysis Results","────────────────────────────",
        f"Total spectra         {n}","",f"R6G detected          {r}/{n}",f"MB detected           {b}/{n}",
        "","Sample identification",*[f"{k:<22}{counts[k]}" for k in CATEGORIES],
        "────────────────────────────",f"{pure.DISPLAY[key]}  |  Multi-label V3.0"])


def convert(payload,meta,*,version=VERSION,models=pure.MODELS):
    if (not isinstance(payload,dict) or payload.get("version")!=version or
            not isinstance(payload.get("rows"),list) or len(payload["rows"])!=len(meta) or not meta):
        raise ValueError("Invalid multi-label response.")
    rows=[]
    for item,info in zip(payload["rows"],meta,strict=True):
        calls=item.get("calls") if isinstance(item,dict) else None
        if (not isinstance(calls,dict) or set(calls)!=set(models)
                or not isinstance(item.get("excluded"),str)):
            raise ValueError("Missing model output.")
        row=dict(info,version=version,excluded=item["excluded"])
        for name in models:
            entry=calls[name]
            if not isinstance(entry,dict) or not {"r6g","mb","result","reason"} <= entry.keys():
                raise ValueError("Incomplete dye scores.")
            r,b,label,reason=entry["r6g"],entry["mb"],entry["result"],entry["reason"]
            if not isinstance(reason,str) or (label=="Unknown")!=bool(reason):
                raise ValueError("Missing rejection reason.")
            if item["excluded"]:
                if r is not None or b is not None or label!="Unknown" or reason!=item["excluded"]:
                    raise ValueError("Invalid input must report Unknown.")
            else:
                if not all(type(v) in (int,float) and isfinite(v) for v in (r,b)):
                    raise ValueError("Invalid dye scores.")
                allowed=(("R6G + MB",) if r>0 and b>0 else ("R6G only",) if r>0 else
                         ("MB only",) if b>0 else ("DI Water","Unknown"))
                if label not in allowed:
                    raise ValueError("Dye scores and label disagree.")
            row[name+"_R6G_detected"]=int(label in ("R6G only","R6G + MB"))
            row[name+"_MB_detected"]=int(label in ("MB only","R6G + MB"))
            suffix="_margin" if name=="pca_svm" else "_logit"
            row[name+"_R6G"+suffix]=r
            row[name+"_MB"+suffix]=b
            row[name+"_result"]=label
            row[name+"_reason"]=reason
        rows.append(row)
    return rows


class MultiReport(ScanReport):
    multilabel=True

    def _inputs(self):
        batches,meta=[],[]
        for sid,_ in self.pairs:
            folder=pure.select(self.root,sid)
            frames=pure.ml.read_frames(folder.parent,sid,v2=True)
            if not frames["calibrated"] or any(m["power"]!="HIGH" or m["integration_ms"]!=300
                                               for m in frames["metadata"]):
                raise ValueError("Select completed, calibrated High 300 ms scans.")
            batches.extend(pure.ml.inference_batches(frames))
            for i,m in enumerate(frames["metadata"],1):
                pos=m.get("position_mm") or {}
                meta.append(dict(session=sid,point=m.get("xy_index",i),source=pure.scan_source(folder),
                                 x_mm=pos.get("X"),y_mm=pos.get("Y"),z_mm=pos.get("Z"),
                                 power=m["power"],integration_ms=m["integration_ms"]))
        self.check(batches)
        return batches,meta

    def _compute(self):
        batches,meta=self._inputs()
        reply=pure.ml._run_worker(VERSION,batches,Path(__file__).with_name("ml_multilabel_worker.py"))
        rows=convert(reply,meta)
        results={name:summary(rows,name) for name in pure.MODELS}
        self.filename=self.save("_multilabel",rows)
        self.header="Multi-label V3.0"
        if any(r["source"]=="Training replay" for r in rows):
            results={k:v+"\nIncludes training data replay." for k,v in results.items()}
        self.models=results

    def adapted(self, key, title):
        """Compute all three baselines once, independently of the V3 predictions."""
        if key not in ADAPTED_MODELS:
            raise ValueError("Unknown multi-label baseline.")
        with self.lock:
            if not hasattr(self, "_adapted_counts"):
                batches, meta = self._inputs()
                worker = Path(__file__).with_name("ml_adapted_worker.py")
                payload = pure.ml._run_worker(ADAPTED_VERSION, batches, worker)
                rows = convert(payload, meta, version=ADAPTED_VERSION, models=ADAPTED_MODELS)
                counts = {m: Counter(r[m + "_result"] for r in rows) for m in ADAPTED_MODELS}
                self.adapted_filename = self.save("_adapted_multilabel", rows)
                self.adapted_replay = any(r["source"] == "Training replay" for r in rows)
                self._adapted_counts = counts
            calls = self._adapted_counts[key]
            n = sum(calls.values())
            both = calls["R6G + MB"]
            return "\n".join([
                f"{title}  |  R6G + MB {both}/{n}",
                f"R6G detected {calls['R6G only'] + both}/{n}  |  MB detected {calls['MB only'] + both}/{n}",
                f"R6G only {calls['R6G only']}  |  MB only {calls['MB only']}",
                f"DI Water {calls['DI Water']}  |  Unknown {calls['Unknown']}",
            ])

