"""Offline V3 study. Fit only from the versioned Data_Base inventory."""
import argparse
import copy
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from source_v3 import ROOT,DIGEST,read_database
if (HERE/"ml_multilabel.py").exists():
    import ml_multilabel as m
else:
    from raman import ml_multilabel as m
from raman import ml_pure_qc as qc
import numpy as np
from scipy.ndimage import gaussian_filter1d
from sklearn.decomposition import PCA
from sklearn.svm import LinearSVC
from threadpoolctl import threadpool_limits
import torch

SEED=319
MAX_EPOCHS=16
BATCH=128
TARGET=np.array([[1,0],[0,1],[0,0]],np.float32)


def sha(p):
    return sha256(p.read_bytes()).hexdigest()


def save(p,data):
    with p.open("x",encoding="utf-8") as f:
        json.dump(data,f,allow_nan=False,indent=2)


def mix(x,y,n,rng):
    # Linear combinations of two independently sampled, noise-scaled local profiles.
    # Coefficients are signal weights, never concentration or volume labels.
    r=x[rng.choice(np.flatnonzero(y==0),n)]
    b=x[rng.choice(np.flatnonzero(y==1),n)]
    w=rng.uniform(.12,.88,(n,1,1))
    return ((w*r+(1-w)*b)/np.sqrt(w*w+(1-w)**2)).astype(np.float32)


def samples(x,y,rng):
    n=len(y)//3
    missing=mix(x,y,n,rng)
    z=np.concatenate((x,missing))
    target=np.vstack([TARGET[y],np.ones((n,2),np.float32)])
    # Fractional band displacement up to 2 cm^-1 with edge replication.
    offset=rng.uniform(-1,1,(len(z),1,1)).astype(np.float32)
    shifted=np.where(offset>0,np.concatenate([z[:,:,:1],z[:,:,:-1]],2),
                     np.concatenate([z[:,:,1:],z[:,:,-1:]],2))
    z=z+abs(offset)*(shifted-z)
    # Preserve small features when exposing the learner to lower signal levels.
    gain=rng.uniform(.65,1.1,(len(z),1,1)).astype(np.float32)
    noise=gaussian_filter1d(rng.standard_normal(z.shape,dtype=np.float32),.65,axis=2)
    weak=gain*z+np.sqrt(np.maximum(0,1-gain**2))*noise
    return m.transform(weak),target


def fit_svm(x,y):
    rng=np.random.default_rng(SEED)
    data=[(m.transform(x),TARGET[y])]+[samples(x,y,rng) for _ in range(4)]
    a=np.concatenate([e[0] for e in data])
    b=np.concatenate([e[1] for e in data])
    flat=a.reshape(len(a),-1).astype(float)
    pca=PCA(56,svd_solver="full")
    pc=pca.fit_transform(flat)
    svms=[LinearSVC(C=.05,dual=False,class_weight="balanced",max_iter=5000,random_state=SEED).fit(pc,b[:,k])
          for k in range(2)]
    if any(not np.array_equal(f.classes_,[0,1]) or f.n_iter_>=5000 for f in svms):
        raise RuntimeError("Invalid SVM fit.")
    model=dict(mean=pca.mean_,components=pca.components_,coef=np.vstack([f.coef_ for f in svms]),
               bias=np.array([f.intercept_[0] for f in svms]))
    if not np.allclose(m.margins("pca_svm",model,a[:128]),
                       np.column_stack([f.decision_function(pc[:128]) for f in svms]),atol=1e-7):
        raise RuntimeError("SVM export changed decision margins.")
    return model


def fit_net(name,x,y,n_epochs,validation=None):
    torch.manual_seed(SEED)
    rng=np.random.default_rng(SEED)
    model=m.build(name)
    opt=torch.optim.AdamW(model.parameters(),lr=.0015,weight_decay=.001)
    loss=torch.nn.BCEWithLogitsLoss()
    best,selected,checkpoint=float("inf"),None,None
    log=[]
    for epoch in range(1,n_epochs+1):
        model.train()
        a,b=samples(x,y,rng)
        z=torch.from_numpy(np.vstack([a,m.transform(x)]))
        t=torch.from_numpy(np.vstack([b,TARGET[y]]))
        total=0.
        for ids in torch.randperm(len(z)).split(BATCH):
            opt.zero_grad(set_to_none=True)
            err=loss(model(z[ids]),t[ids])
            if not torch.isfinite(err):
                raise RuntimeError("Invalid BCE loss")
            err.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(),2.)
            opt.step()
            total+=float(err.detach())*len(ids)
        row=dict(epoch=epoch,train_bce=total/len(z))
        if validation is not None:
            v,ref=validation
            outputs=m.margins(name,model,v)
            score=float(loss(torch.from_numpy(outputs),torch.from_numpy(ref)))
            row["validation_bce"]=score
            if score<best:
                best,selected,checkpoint=score,epoch,copy.deepcopy(model.state_dict())
        log.append(row)
        print(name,epoch,[round(v,5) for v in list(row.values())[1:]],flush=True)
    if checkpoint is not None:
        model.load_state_dict(checkpoint,strict=True)
    return model.eval(),selected or n_epochs,log


def diagnostic(name,model,x,y,obs,gate,seed):
    raw=m.margins(name,model,m.transform(x))
    pred=raw>0
    blank=m.blank_pass(obs,gate)
    labels=np.array([m.identify(a,b,c) for (a,b),c in zip(pred,blank,strict=True)])
    ideal=np.array([m.CATEGORIES[i] for i in [0,1,3]])[y]
    synth=mix(x,y,len(x)//3,np.random.default_rng(seed))
    extra=m.margins(name,model,m.transform(synth))>0
    return dict(measured_pure=len(y),correct=int((labels==ideal).sum()),
                false_dual=int(pred.all(1).sum()),unknown=int((labels=="Unknown").sum()),
                by_class={qc.LABELS[k]:{cat:int(((y==k)&(labels==cat)).sum()) for cat in m.CATEGORIES}
                          for k in range(3)},
                synthetic_count=len(extra),synthetic_both=int(extra.all(1).sum()))


def run(out,d):
    begin=time.monotonic()
    out.mkdir(parents=True,exist_ok=False)
    if str(d["digest"])!=DIGEST:
        raise ValueError("Incompatible library")
    x=m.profiles(d["x"])
    y,obs,groups=d["labels"],d["obs"],d["groups"]
    tr,val,hold=[d["split"]==s for s in ("train","validation","test")]
    if [tr.sum(),val.sum(),hold.sum()]!=[3600,1200,1200]:
        raise ValueError("Unexpected group split")
    if any(set(groups[a])&set(groups[b]) for a,b in [(tr,val),(tr,hold),(val,hold)]):
        raise ValueError("Split leakage")
    vg=mix(x[val],y[val],400,np.random.default_rng(320))
    validation=(m.transform(np.concatenate([x[val],vg])),np.vstack([TARGET[y[val]],np.ones((400,2),np.float32)]))
    water=qc.fit_blank(obs[tr,:6],y[tr],groups[tr])
    report=dict(seed=SEED,split_digest=DIGEST,
                split={name:sorted(set(groups[d["split"]==name].tolist())) for name in ("train","validation","test")},
                calibration="Each head uses a fixed zero margin. Selection uses validation BCE.",
                augmentation="On-the-fly paired same-partition R6G + MB profiles. Signal fraction uniform 0.12 to 0.88. Never real mixture measurements.",
                validation={},holdout={},selected={},losses={})
    for name in m.NAMES:
        if name=="pca_svm":
            obj=fit_svm(x[tr],y[tr])
        else:
            obj,n,history=fit_net(name,x[tr],y[tr],MAX_EPOCHS,validation)
            report["selected"][name]=n
            report["losses"][name]=history
        report["validation"][name]=diagnostic(name,obj,x[val],y[val],obs[val],water,320)
        report["holdout"][name]=diagnostic(name,obj,x[hold],y[hold],obs[hold],water,321)
        print(name,"holdout",report["holdout"][name],flush=True)
    save(out/"evaluation.json",report)
    print("Refitting on the 6000 original pure points",flush=True)
    model_dir=out/"models"
    model_dir.mkdir()
    full_water=qc.fit_blank(obs[:,:6],y,groups)
    svm=fit_svm(x,y)
    np.savez(model_dir/"pca_svm.npz",**svm)
    final={}
    for name in m.NAMES[1:]:
        model,n,log=fit_net(name,x,y,report["selected"][name])
        torch.save(model.state_dict(),model_dir/(name+".pt"))
        final[name]=log
    save(out/"refit.json",final)
    manifest=dict(version=m.VERSION,order=list(m.LABELS),models=list(m.NAMES),centers=list(m.CENTERS),
                  grid=[330,3200,2],seed=SEED,split_sha256=DIGEST,source_points=len(y),source_grids=sorted(set(groups.tolist())),
                  measured_mixture_training_points=0,synthetic_profile_pairs_per_epoch=2000,
                  decision_rule="SVM margins > 0 and independent neural logits > 0 (sigmoid > 0.5).",
                  neural_epochs=report["selected"],water=full_water,
                  sha256={p.name:sha(p) for p in model_dir.iterdir()},implementation=sha(Path(m.__file__)),
                  trainer=sha(Path(__file__)),reader=sha(HERE/"source_v3.py"))
    save(model_dir/"manifest.json",manifest)
    print("Release",sha(model_dir/"manifest.json"),"seconds",round(time.monotonic()-begin),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",required=True,type=Path)
    cfg=p.parse_args()
    torch.set_num_threads(4)
    torch.set_num_interop_threads(1)
    with threadpool_limits(limits=1,user_api="blas"):
        run(cfg.out,read_database())

