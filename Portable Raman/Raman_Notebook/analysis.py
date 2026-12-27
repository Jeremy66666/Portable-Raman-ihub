"""Raman ML notebook report. Inputs are validated by sync_session.py on Windows."""
from pathlib import Path
from hashlib import sha256
import csv
import io
import json
import math
import sys

BASE = Path.home() / "work/.raman-ml"
NAMES = ("pca_svm_v2", "baseline_pca_svm", "baseline_cnn", "baseline_ramanformer")
TITLES = ("PCA-SVM V2.1", "PCA-SVM", "DeepCNN", "RamanFormer")
SCORES = ("raw_R6G", "raw_MB", "raw_adenine")
LABELS = ("R6G", "MB", "Ade")
TOLERANCE = 1e-5
HEADER = ("session_id", "started_utc", "point", "x_mm", "y_mm", "z_mm", "power",
          "integration_ms", "offset_cm_1", "model", "threshold", *SCORES,
          "prediction", "shared_qc_rejection")


def measurement(sid):
    folder = BASE / "sessions"
    snapshots = {p.stem: p for p in folder.glob("*.json") if p.is_file() and not p.is_symlink()}
    if sid == "latest":
        sid = max(snapshots, key=lambda name: snapshots[name].stat().st_mtime_ns, default="")
    if sid not in snapshots:
        raise ValueError("Select a synchronized Raman session.")
    data = json.loads(snapshots[sid].read_bytes())
    if data["session_id"] != sid:
        raise ValueError("Wrong session.")
    for name,digest in data["bundle"].items():
        path = BASE / name
        if not path.resolve().is_relative_to(BASE) or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Model or inference code changed since synchronization: {name}")
    return data


def decisions(data, result):
    rows = []
    for i,(meta,pred) in enumerate(zip(data["metadata"],result["rows"],strict=True),1):
        pos = meta["position_mm"] or {}
        reason = pred["reason"]
        for name in NAMES:
            scores = pred["scores"].get(name)
            if scores is None:
                if not reason:
                    raise ValueError("Missing model output")
                scores = [None]*3
            else:
                if len(scores)!=3 or not all(math.isfinite(s) and 0<=s<=1 for s in scores):
                    raise ValueError("Invalid model output")
            if reason:
                label = "REJECTED"
            else:
                label = "+".join(k for k,s in zip(LABELS,scores) if s>=result["threshold"]) or "UNKNOWN"
            values = [data["session_id"],data["started_utc"],i,*(pos.get(a) for a in "XYZ"),
                      meta["power"],meta["integration_ms"],data["calibration_offset"],
                      name,result["threshold"],*scores,label,reason]
            rows.append(dict(zip(HEADER,values,strict=True)))
    return rows


def audit_campaign(rows):
    path = BASE / "references" / (rows[0]["session_id"] + ".csv")
    if not path.is_file():
        return None
    with path.open(encoding="utf-8-sig",newline="") as handle:
        records = list(csv.DictReader(handle))
    reference = {(int(row["point"]),row["model"]):row for row in records}
    if len(reference) != len(records) or set(reference) != {(r["point"],r["model"]) for r in rows}:
        raise ValueError("Campaign point or model set differs.")
    checks = {name:dict(matched=0, scores=0, delta=0.) for name in NAMES}
    for row in rows:
        target = reference[row["point"],row["model"]]
        item = checks[row["model"]]
        for name in HEADER:
            value = row[name]
            if name in SCORES and value is not None:
                base = float(target[name])
                if not math.isfinite(base):
                    raise ValueError("Invalid reference score")
                item["scores"] += 1
                item["delta"] = max(item["delta"],abs(base-value))
            elif name in ("prediction","shared_qc_rejection"):
                continue
            elif ("" if value is None else str(value)) != target[name]:
                raise ValueError(f"Campaign metadata differs at point {row['point']} ({name})")
        if all(row[k] == target[k] for k in ("prediction","shared_qc_rejection")):
            item["matched"] += 1
    return checks


def plot(data, similarity, limit, aligned, grid, passed):
    import numpy as np
    from matplotlib.figure import Figure
    from matplotlib import rc_context
    from IPython.display import Image,display
    dark,raw = np.array(data["dark"]),np.array(data["points"])
    axis = np.array(data["shift_cm_1"])
    n = len(raw)
    navy,teal,blue,amber,muted = "#142D45","#027C74","#2859B2","#B34B1C","#4E6478"
    with rc_context({"font.family":"DejaVu Sans","font.size":10,"axes.spines.top":False,
                     "axes.spines.right":False,"axes.edgecolor":"#CBD8DF","axes.labelcolor":muted,
                     "xtick.color":muted,"ytick.color":muted,"figure.facecolor":"white"}):
        fig = Figure(figsize=(11.3,6.7),dpi=132)
        ax,bx,cx,dx = fig.subplots(2,2).flat
        fig.subplots_adjust(left=.085,right=.972,top=.821,bottom=.094,hspace=.65,wspace=.25)
        fig.text(.033,.939,"Raman spectra",color=navy,weight="bold",size=19)
        fig.text(.97,.94,f"{sum(passed)} / {n} points passed QC",ha="right",
                 size=14,weight="bold",color=teal if all(passed) else amber)
        m = data["metadata"][0]
        fig.text(.034,.896,f"{data['session_id']}     /     {m['power']}   ·   {m['integration_ms']} ms"
                 f"     /     Axis offset {data['calibration_offset']:+.3f} cm⁻¹",size=10,color=muted)
        for a,title in zip((ax,bx,cx,dx),("01   Detector counts","02   After dark subtraction",
                         "03   Baseline corrected and aligned","04   Similarity to training spectra")):
            a.set_title(title,loc="left",fontsize=12,color=navy,weight="bold",pad=10)
            a.set_axisbelow(True)
            a.grid(axis="y",color="#E4ECF1",linewidth=.8)
            a.tick_params(length=0,pad=5,labelsize=9)
        for a in (ax,bx,cx):
            a.set_xlabel("Raman shift (cm⁻¹)",fontsize=9)
            a.set_ylabel("Counts",fontsize=9)
            a.set_xlim(330,3200)
        for a,x,y,c in ((ax,axis,raw,blue),(bx,axis,raw-dark,teal),(cx,grid,aligned,blue)):
            if len(y):
                a.fill_between(x,np.min(y,axis=0),np.max(y,axis=0),color=c,alpha=.22,lw=0)
                a.plot(x,np.median(y,axis=0),lw=1,color=c,label="Median")
                window=y[:,(x>=330)&(x<=3200)]
                bounds=[window.min(),window.max()]
                if a is ax:
                    a.plot(axis,dark,color=amber,lw=.9,label="Dark")
                    bounds.append(dark[(axis>=330)&(axis<=3200)].min())
                    a.legend(loc="upper center",ncol=2,frameon=False,fontsize=9)
                margin=max(1,(max(bounds)-min(bounds))*.08)
                a.set_ylim(min(bounds)-margin,max(bounds)+margin)
            else:
                a.text(.5,.5,"No eligible spectra",transform=a.transAxes,ha="center")
        x=np.arange(1,n+1)
        dx.bar(x,similarity,width=.65,color=[teal if p else amber for p in passed])
        dx.axhline(limit,color=navy,linestyle="--",lw=1.2)
        dx.text(.975,limit+.032,f"Minimum r = {limit:.3f}",transform=dx.get_yaxis_transform(),
                ha="right",color=navy,fontsize=9)
        dx.set_ylim(min(-.02,min((s for s in similarity if np.isfinite(s)),default=0)-.05),1.02)
        dx.set_xlabel("Scan point",fontsize=9)
        dx.set_ylabel("Correlation (r)",fontsize=9)
        dx.set_xticks(x[::max(1,math.ceil(n/12))])
        buf=io.BytesIO()
        fig.savefig(buf,format="png",dpi=132)
        display(Image(data=buf.getvalue(), format="png",width=1000))
        fig.clear()


def analyze(sid):
    if Path(sys.prefix) != BASE / "env":
        raise RuntimeError("Use the Python (Raman ML) kernel.")
    data = measurement(sid)
    code = str(BASE/"iHub_Raman")
    if code not in sys.path:
        sys.path.insert(0,code)
    from raman import ml_baselines, ml_v2
    import numpy as np
    if Path(ml_baselines.__file__).resolve() != BASE/"iHub_Raman/raman/ml_baselines.py":
        raise RuntimeError("An unrelated Raman module is loaded. Restart the kernel.")
    print(f"Python (Raman ML)  |  {data['session_id']}  |  4 models  |  CPU",flush=True)
    # Run the frozen model code on raw counts before opening any reference CSV.
    result = ml_baselines.infer("baseline_compare",data)
    rows = decisions(data,result)
    count = len(data["points"])
    checks = audit_campaign(rows)
    passed = [not r["reason"] for r in result["rows"]]
    # Repeat preprocessing for display, without changing the inputs to inference.
    batch,indices=[],[]
    for i,raw in enumerate(data["points"]):
        processed,reason = ml_v2.correct(raw,data["dark"])
        if processed is not None:
            batch.append(processed)
            indices.append(i)
    bundle = ml_v2.load_model()
    sim = np.full(count,np.nan)
    aligned = np.empty((0,len(ml_v2.GRID)))
    if batch:
        aligned = ml_v2.align(batch,data["shift_cm_1"])
        sim[indices] = ml_v2.similarity(aligned,bundle)
    output = BASE/"results"
    output.mkdir(exist_ok=True)
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf,fieldnames=HEADER)
    writer.writeheader()
    writer.writerows(rows)
    encoded = buf.getvalue().encode("utf-8-sig")
    dest = output / (data["session_id"]+"_"+sha256(encoded).hexdigest()[:12]+".csv")
    if not dest.exists():
        with dest.open("xb") as f:
            f.write(encoded)
    if dest.read_bytes() != encoded:
        raise ValueError("Report path conflict.")
    plot(data,sim,bundle["min_similarity"],aligned,ml_v2.GRID,passed)
    print("Band = pointwise range. Line = median. Each plot uses the original session calibration.")
    print("\nPoint    X (mm)    Y (mm)   Peak (cm⁻¹)    SNR        r    V2.1        PCA-SVM     DeepCNN     RamanFormer")
    def num(v,w,p):
        return f"{v:{w}.{p}f}" if v is not None and math.isfinite(v) else f"{'--':>{w}}"
    for i,(meta,metrics) in enumerate(zip(data["metadata"],data["metrics"],strict=True)):
        pos=meta["position_mm"] or {}
        labels=" ".join(f"{r['prediction']:<11}" for r in rows[i*4:i*4+4])
        if count<=30 or i<15 or i>=count-3:
            print(f"{i+1:>4}  {num(pos.get('X'),8,4)}  {num(pos.get('Y'),8,4)}   "
                  f"{num(metrics['strongest_cm_1'],10,2)}  {num(metrics['snr'],6,1)}  "
                  f"{num(sim[i],7,3)}    {labels}")
        elif i==15:
            print(" ...   Remaining points in the CSV")
    print("\nCandidate threshold 0.50   |   R6G / methylene blue / adenine")
    if not all(passed):
        from collections import Counter
        for reason,n in Counter(r["reason"].split(" (")[0] for r in result["rows"] if r["reason"]).items():
            print(f"REJECTED  {n} point(s)  ·  {reason}")
        print("Rejected scores are for audit only. They cannot establish presence or absence.")
    if checks is None:
        print("\nNo Campaign reference supplied. Comparison skipped.")
    else:
        print("\nCampaign comparison     Same label and QC     Raw scores     Max absolute difference")
        for model,title in zip(NAMES,TITLES):
            stat=checks[model]
            print(f"{title:<23} {stat['matched']:>5}/{count:<9}       {stat['scores']:>5}            {stat['delta']:.3g}")
        matched=sum(x["matched"] for x in checks.values())
        nscore=sum(x["scores"] for x in checks.values())
        delta=max(x["delta"] for x in checks.values())
        ok=matched==len(rows) and delta<=TOLERANCE
        print(f"\n{'MATCH' if ok else 'DIFFERENCE'}   {matched}/{len(rows)} labels and QC reasons"
              f"   |   {nscore} scores   |   max |Δ| {delta:.6g}   |   tolerance {TOLERANCE:g}")
        print("Agreement between implementations does not measure accuracy against sample labels.")
    print(f"Notebook CSV   {dest}")
    return dict(data=data,rows=rows,checks=checks,aligned=aligned,similarity=sim,csv=dest)
