"""Build a separate, offline multi-label control release. No scan or test-set input."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
import sklearn
from threadpoolctl import threadpool_limits
import torch
from torch import nn

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from raman import ml_adapted as a, ml_adapted_svm as svm, ml_pure as pure, ml_v2 as v2
from raman import ml_pure_qc as qc

ROOT = HERE.parent
LIB = ROOT / "Machine_Learning"
SPLIT = LIB / "experiments/pure_300ms_v2_2_20261228/run_01/split.csv"
SEED = 319
TARGET = np.array([[1, 0], [0, 1], [0, 0]], np.float32)
LIMIT = {"deepcnn": 50, "ramanformer": 30}
BATCH = 128


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, allow_nan=False, indent=2)


def database():
    if SPLIT.resolve(strict=True) != SPLIT or sha(SPLIT) != a.SPLIT_SHA:
        raise ValueError("Training inventory changed")
    with SPLIT.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 6000 or set(q["session"] for q in rows) != set(pure.TRAINING_GRIDS):
        raise ValueError("Expected the frozen 15 pure grids")
    seen, sources, files = set(), {}, {}
    raw_all, paired_all, clean_all, axes, obs = [], [], [], [], []
    for i in range(0, 6000, 400):
        group = rows[i:i+400]
        name, label, split = (group[0][k] for k in ("session", "label", "split"))
        folder = ROOT / "Data_Base" / label / name
        if (folder.resolve(strict=True) != folder or
                name not in pure.TRAINING_GRIDS[pure.LABELS.index(label)::3]):
            raise ValueError("Unexpected pure grid")
        f = pure.ml.read_frames(folder.parent, name, v2=True)
        if not f["calibrated"] or len(f["points"]) != 400:
            raise ValueError("Incomplete or uncalibrated grid")
        axis = v2.axis_array(f["shift_cm_1"])
        paired, cleaned, edges = [], [], []
        for q, (raw, dark, meta) in zip(group, pure.ml.paired_points(f), strict=True):
            for file_key, h in (("file", "sha256"), ("dark_file", "dark_sha256")):
                path = ROOT / q[file_key]
                if path not in files:
                    if path.parent != folder or path.resolve(strict=True) != path:
                        raise ValueError("Unexpected input file")
                    files[path] = sha(path)
                if files[path] != q[h]:
                    raise ValueError(f"Changed measurement {path.name}")
            sig = hashlib.sha256(np.asarray(raw, dtype="<u2").tobytes()).hexdigest()
            if (q["label"] != label or q["session"] != name or q["split"] != split or
                    sources.setdefault(q["source_session"], split) != split or
                    sig != q["counts_sha256"] or sig in seen or int(q["point"]) != meta["xy_index"] or
                    meta["power"] != "HIGH" or meta["integration_ms"] != 300):
                raise ValueError("Training record or group identity mismatch")
            seen.add(sig)
            signal, reason = v2.correct(raw, dark)
            if reason or signal is None:
                raise ValueError("Invalid training spectrum")
            diff = np.asarray(raw, float) - dark
            paired.append(diff[90:])
            edges.append(qc.edge_contrast(diff, axis))
            cleaned.append(signal)
        x, p = v2.align(cleaned, axis), v2.align(paired, axis)
        obs.append(np.column_stack([qc.observations(x, p), edges]))
        raw_all.append(np.asarray(f["points"], np.float32))
        paired_all.append(p)
        clean_all.append(x)
        axes.append(np.broadcast_to(axis, (400, 2048)))
        print("Verified", name, split, flush=True)
    y = np.array([pure.LABELS.index(q["label"]) for q in rows])
    groups = np.array([q["session"] for q in rows])
    split = np.array([q["split"] for q in rows])
    for key, n in (("train", 1200), ("validation", 400), ("test", 400)):
        if not np.array_equal(np.bincount(y[split == key]), [n]*3):
            raise ValueError("Invalid partition counts")
    return (dict(pca_svm=np.concatenate(paired_all), deepcnn=np.concatenate(raw_all),
                 ramanformer=np.concatenate(clean_all)), y, groups, split,
            np.concatenate(axes), np.concatenate(obs))


def pool(x, y, seed):
    # Signal weights only. All parent indices are local to this partition.
    rng = np.random.default_rng(seed)
    n = len(y)//3
    left = rng.choice(np.flatnonzero(y == 0), n)
    right = rng.choice(np.flatnonzero(y == 1), n)
    weight = rng.uniform(.12, .88, (n, 1)).astype(np.float32)
    both = weight*x[left] + (1.-weight)*x[right]
    return np.vstack([x, both]), np.vstack([TARGET[y], np.ones((n, 2), np.float32)])


def tensors(name, x, y, seed, device):
    full, targets = pool(x, y, seed)
    return (torch.from_numpy(a.inputs(name, full)).to(device), torch.from_numpy(targets).to(device))


def shift_table(axes, device):
    axis = axes[0]
    if not np.allclose(axes, axis, atol=1.e-6, rtol=0):
        raise ValueError("Raw convex pairs require a common calibrated axis")
    return torch.tensor(np.array([np.interp(axis-s, axis, np.arange(2048))
                                  for s in range(-3, 4)]), dtype=torch.float32, device=device)


def augment_liu(x, target, table):
    # Apply the raw-spectrum augmentations to each of the four label pairs.
    coords = table[torch.randint(len(table), (len(x),), device=x.device)]
    lo = coords.long()
    x = torch.lerp(x.gather(1, lo), x.gather(1, (lo+1).clamp(max=2047)), coords-lo)
    x = x * (1 + .01*torch.randn_like(x))
    out = x.clone()
    groups = (2*target[:, 0] + target[:, 1]).long()
    for k in range(4):
        subset = x[groups == k]
        chosen = (groups == k) & (torch.rand(len(x), device=x.device) < .5)
        coeff = torch.rand(int(chosen.sum()), len(subset), device=x.device)
        coeff /= coeff.sum(1, keepdim=True)
        out[chosen] = coeff @ subset
    return out


def train_net(name, x, y, axes, device, epochs, validation=None):
    torch.manual_seed(SEED)
    net = a.build(name).to(device)
    table, scheduler = None, None
    if name == "deepcnn":
        table = shift_table(axes, device)
        for layer in net.modules():
            if isinstance(layer, (nn.Conv1d, nn.Linear)):
                nn.init.normal_(layer.weight, 0., .05**.5)
                nn.init.zeros_(layer.bias)
        opt = torch.optim.Adam(net.parameters(), lr=.001)
    else:
        opt = torch.optim.SGD(net.parameters(), lr=.02, momentum=.9, weight_decay=.0001)
        scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=LIMIT[name])
    # Each dye has the same number of positives and negatives after augmentation.
    loss = nn.BCEWithLogitsLoss()
    history, best, selected = [], float("inf"), 0
    for epoch in range(1, epochs+1):
        net.train()
        data, targets = tensors(name, x, y, SEED + (epoch-1)*1000, device)
        data = (augment_liu(data, targets, table) if name == "deepcnn"
                else data + .01*torch.randn_like(data))
        total = torch.zeros((), device=device)
        for ix in torch.randperm(len(data), device=device).split(BATCH):
            opt.zero_grad(set_to_none=True)
            err = loss(net(data[ix]), targets[ix])
            err.backward()
            opt.step()
            total += err.detach()*len(ix)
        if scheduler:
            scheduler.step()
        record = dict(epoch=epoch, train_bce=float(total)/len(data))
        if validation is not None:
            net.eval()
            with torch.inference_mode():
                val_x, val_y = validation
                output = torch.cat([net(batch) for batch in val_x.split(BATCH)])
                score = float(loss(output, val_y))
            record["validation_bce"] = score
            if score < best-1.e-4:
                selected, best = epoch, score
        if not np.isfinite(list(record.values())).all():
            raise ValueError("Nonfinite loss")
        history.append(record)
        print(name, "select" if validation else "refit", record, flush=True)
        if validation and epoch-selected >= 6:
            break
    return net.cpu().eval(), selected or epochs, history


def run(out, device):
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    torch.set_num_threads(5)
    torch.set_num_interop_threads(1)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    torch.backends.cudnn.allow_tf32 = False
    with threadpool_limits(limits=1, user_api="blas"):
        data, y, group, split, axes, obs = database()
    train, val = split == "train", split == "validation"
    print("Axes spread", np.ptp(axes, axis=0).max(), flush=True)
    report = dict(seed=SEED, input_hash=a.SPLIT_SHA, torch=str(torch.__version__),
                  sklearn=sklearn.__version__, numpy=np.__version__, device=device,
                  split={s:sorted(set(group[split == s].tolist())) for s in ("train","validation","test")},
                  training="Grid-based development. All 6000 measured pure rows in final refit.",
                  validation="1200 pure and 400 synthetic. No real mixtures.",
                  epochs={}, curves={})
    folder = out / "models"
    folder.mkdir()
    for key in a.KEYS[1:]:
        x = data[key]
        selected = train_net(key, x[train], y[train], axes[train], device, LIMIT[key],
                             tensors(key, x[val], y[val], 320, device))
        report["epochs"][key] = selected[1]
        model, _, log = train_net(key, x, y, axes, device, selected[1])
        report["curves"][key] = dict(selection=selected[2], refit=log)
        with torch.inference_mode():
            if not torch.isfinite(model(torch.from_numpy(a.inputs(key, x[:16])))).all():
                raise ValueError("Invalid CPU refit")
        torch.save(model.state_dict(), folder/(key+".pt"))
        save(out/(key+"_log.json"), report["curves"][key])
        del selected, model
    print("Fitting Li-inspired PCA-SVM", flush=True)
    with threadpool_limits(limits=1, user_api="blas"):
        x = data["pca_svm"]
        def part(mask, seed):
            full, targets = pool(x[mask], y[mask], seed)
            return svm.features(full), targets
        weights, report["pca_svm"] = svm.fit(*part(train, SEED), *part(val, 320), *part(slice(None), SEED))
        np.savez(folder/"pca_svm.npz", **weights)
    report["elapsed_seconds"] = time.monotonic()-start
    save(out/"training.json", report)
    manifest = dict(version=a.VERSION, order=a.ORDER, models=a.KEYS, source_points=len(y),
                    source_grids=sorted(set(group.tolist())), split_sha256=a.SPLIT_SHA,
                    measured_mixture_training_points=0, synthetic_pairs_per_full_pool=len(y)//3,
                    weights=[.12,.88], decision="Independent margins and logits > 0",
                    water=qc.fit_blank(obs[:,:6], y, group), epochs=report["epochs"],
                    trainer=sha(Path(__file__)), training_log=sha(out/"training.json"),
                    implementation={Path(m.__file__).name:sha(Path(m.__file__)) for m in (a, svm)},
                    sha256={p.name:sha(p) for p in folder.iterdir()})
    save(folder/"manifest.json", manifest)
    print("Completed", report["epochs"], sha(folder/"manifest.json"), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    p.add_argument("--run", type=int, required=True)
    args = p.parse_args()
    if not 1 <= args.run <= 999:
        p.error("Choose a new run number 1-999")
    run(LIB / "experiments" / "adapted_multilabel_v1" / f"run_{args.run:02d}", args.device)
