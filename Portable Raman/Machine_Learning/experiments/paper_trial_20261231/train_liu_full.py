"""Liu 2017, one raw-spectrum run. Use only frozen Data_Base counts. No candidate promotion."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from time import monotonic
import sys

import numpy as np
import torch
from torch import nn

HERE = Path(__file__).resolve().parent
ROOT = Path("D:/Portable Raman")
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "iHub_Raman"))
from raman import machine_learning as ml, ml_pure as pure
from paper_liu import Liu, raw_input

SEED = 42
SPLIT = ROOT / "Machine_Learning/experiments/pure_300ms_v2_2_20261228/run_01/split.csv"
SPLIT_HASH = "799034c0331067ada76de8dafbc5465cc49bc04821eb398d70d1a9ea650bdfe8"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source():
    if sha(SPLIT) != SPLIT_HASH:
        raise ValueError("Frozen 15-grid manifest mismatch")
    with SPLIT.open(encoding="utf-8-sig", newline="") as file:
        records = list(csv.DictReader(file))
    if len(records) != 6000:
        raise ValueError("Expected 6000 measurements")
    arrays, axes, truth, groups = [], [], [], []
    seen = set()
    for index in range(0, len(records), 400):
        part = records[index:index + 400]
        name, label = part[0]["session"], part[0]["label"]
        if name not in pure.TRAINING_GRIDS or label not in pure.LABELS or name in groups:
            raise ValueError("Invalid source grid")
        groups.append(name)
        parent = ROOT / "Data_Base" / label
        if (parent/name).resolve(strict=True) != parent/name:
            raise ValueError("Unexpected data location")
        f = ml.read_frames(parent, name, v2=True)
        if not f["calibrated"] or len(f["points"]) != 400:
            raise ValueError("Grid or calibration mismatch")
        axis = np.asarray(f['shift_cm_1'], dtype=float)
        if axis.shape != (2048,) or not np.isfinite(axis).all() or np.any(np.diff(axis) <= 0):
            raise ValueError('Invalid detector axis')
        for (raw, dark, meta), row in zip(ml.paired_points(f), part, strict=True):
            code = hashlib.sha256(np.asarray(raw, dtype="<u2").tobytes()).hexdigest()
            if (row['session'] != name or row['label'] != label or meta['power'] != 'HIGH'
                    or meta['integration_ms'] != 300 or row['counts_sha256'] != code or code in seen
                    or int(row['point']) != meta['xy_index'] or max(max(raw), max(dark)) >= 65535):
                raise ValueError("Grid content differs from frozen training manifest")
            seen.add(code)

        arrays.append(raw_input(f["points"]))
        axes.append(np.broadcast_to(axis, (400, 2048)))
        truth.extend([pure.LABELS.index(label)] * len(part))
    return np.concatenate(arrays), np.asarray(truth), groups, np.concatenate(axes)


def shifts(axes):
    # Precompute fractional detector indices for shifts from -3 to +3 cm^-1.
    unique, ids = np.unique(axes, axis=0, return_inverse=True)
    table = np.array([[np.interp(a - s, a, np.arange(2048)) for s in range(-3,4)]
                      for a in unique], dtype=np.float32)
    return torch.from_numpy(table), torch.from_numpy(ids.reshape(-1))


def augment(x, y, table, ids):
    coords = table[ids, torch.randint(7,(len(x),))]
    lo = coords.long()
    signal = torch.lerp(x.gather(1,lo), x.gather(1,(lo+1).clamp(max=2047)), coords-lo)
    signal = signal*(1 + .01 * torch.randn_like(signal))
    # Retain individual augmented examples. For combinations, use the full
    # training pool of the same class. Never combine different classes.
    result = signal.clone()
    for k in range(3):
        pool = signal[y == k]
        chosen = (y == k) & (torch.rand(len(y)) < .5)
        coeff = torch.rand(int(chosen.sum()), len(pool))
        coeff /= coeff.sum(dim=1, keepdim=True)
        result[chosen] = coeff @ pool
    return result


def train(folder):
    folder.mkdir(exist_ok=False, parents=True)
    start = monotonic()
    torch.set_num_threads(5)
    torch.set_num_interop_threads(1)
    torch.manual_seed(SEED)
    rng = np.random.default_rng(SEED)
    x, y, groups, axes = source()
    reserved = [int(rng.choice(np.where(y==i)[0])) for i in range(3)]
    train = np.setdiff1d(np.arange(len(y)), reserved)
    X, Y = torch.from_numpy(x[train]), torch.from_numpy(y[train])
    table, ids = shifts(axes[train])
    model = Liu()
    for layer in model.modules():
        if isinstance(layer,(nn.Conv1d,nn.Linear)):
            nn.init.normal_(layer.weight, 0., .05**.5)
            nn.init.zeros_(layer.bias)
    opt = torch.optim.Adam(model.parameters(),lr=.001,betas=(.9,.999),eps=1e-8)
    lossfn = nn.CrossEntropyLoss(weight=1./torch.bincount(Y).float())
    history, best, best_loss = [], 0, float("inf")
    print("Training",X.shape, "raw counts. Reserved 1 per class.",flush=True)
    for epoch in range(1,51):
        model.train()
        total = 0
        augmented = augment(X,Y,table,ids)
        for indices in torch.randperm(len(Y)).split(128):
            signal, labels = augmented[indices], Y[indices]
            opt.zero_grad(set_to_none=True)
            logits = model(signal[:,None,:])
            loss = lossfn(logits,labels)
            if not torch.isfinite(loss):
                raise ValueError("Nonfinite training loss")
            loss.backward()
            opt.step()
            total += float(loss.detach())*len(labels)
        loss = total/len(Y)
        history.append({"epoch":epoch,"augmented_train_loss":loss,"elapsed_s":monotonic()-start})
        print("Epoch",epoch,"loss",round(loss,6),"elapsed",int(monotonic()-start),flush=True)
        if loss < best_loss - 1e-4:
            best, best_loss = epoch, loss
            torch.save(model.state_dict(), folder/"liu.pt")
        (folder/"training_log.json").write_text(json.dumps(history,indent=2))
        if epoch - best >= 6:
            break
    model.load_state_dict(torch.load(folder/"liu.pt", weights_only=True, map_location="cpu"))
    model.eval()
    with torch.inference_mode():
        logits = model(X[:8,None,:])
        assert torch.isfinite(logits).all() and logits.shape == (8,3)
    info = dict(paper="10.1039/C7AN01371J", seed=SEED, groups=groups, split_sha256=SPLIT_HASH,
                train_count=len(train), reserved_one_per_class=reserved, selected_epoch=best,
                training_loss=best_loss, weights_sha256=sha(folder/"liu.pt"),
                implementation_sha256=sha(HERE/"paper_liu.py"), training_sha256=sha(Path(__file__)),
                trial="One repetition of raw-spectrum protocol. No independent accuracy claim.",
                local_choices="PyTorch. Batch 128. Training-loss patience 6 and min_delta 0.0001. "
                "Raw 2048 counts in ADC units / 65535. Random +/-3 cm^-1, 1% proportional Gaussian noise, "
                "50% chance of random convex weights over all training spectra of the same class, LeakyReLU slope 0.3. "
                "Three local labels. Reserved observations not used for model selection or reporting.")
    (folder/"liu.json").write_text(json.dumps(info,indent=2))
    print("Saved epoch",best,"to",folder,flush=True)


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,required=True)
    train(p.parse_args().out)

