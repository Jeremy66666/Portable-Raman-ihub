"""V2.2 candidate experiments. Only the isolated training worker imports this module."""
import copy
from datetime import datetime
from hashlib import sha256
from itertools import product
from pathlib import Path
import sys
from uuid import uuid4


def _partition(t, cfg, meta, sources, x):
    """Assign whole grids. The shared R6G 03/04 acquisition must stay together."""
    assignments = {name: row["split"] for name, row in sources.items()}
    if cfg["split"] == "swap":
        names = dict(train="train", validation="test", test="validation")
        assignments = {key: names[value] for key, value in assignments.items()}
    elif cfg["split"] == "seeded":
        rng = t.np.random.default_rng(cfg["seed"])
        for label in t.CLASSES:
            grids = sorted(name for name, row in sources.items() if row["label"] == label)
            for name in grids:
                assignments[name] = "train"
            if label == "R6G":
                grids = [name for name in grids if not name.endswith(("_03", "_04"))]
            rng.shuffle(grids)
            assignments[grids[0]], assignments[grids[1]] = "validation", "test"

    owners = {}
    rows = []
    for row in meta:
        split = assignments[row["session"]]
        for field in ("source_session", "dark_sha256"):
            key = (field, row[field])
            t.check(owners.setdefault(key, split) == split, "Shared acquisition or dark across splits")
        rows.append(dict(row, split=split))
    updated = {}
    for start in range(0, len(rows), 400):
        name = rows[start]["session"]
        chunk = rows[start:start + 400]
        t.check(len(chunk) == 400 and all(r["session"] == name for r in chunk), "Incomplete grid")
        updated[name] = dict(sources[name], split=assignments[name],
                             aligned_normalized_sha256=sha256(x[start:start + 400].tobytes()).hexdigest())
    parts = {}
    for split, count in zip(t.base.SPLITS, (1200, 400, 400), strict=True):
        idx = [i for i, row in enumerate(rows) if row["split"] == split]
        for label in t.CLASSES:
            t.check(sum(rows[i]["label"] == label for i in idx) == count, "Unbalanced grid split")
        parts[split] = t.np.array(idx)
    return rows, updated, parts


def _blank(t, obs, y, groups, quantile):
    gate = t.qc.fit_blank(obs, y, groups)
    if quantile != gate["tail"]:
        # Recompute the same leave-one-water-grid-out scores at the requested quantile.
        blank = y == t.qc.BLANK
        values, ids = obs[blank, :len(t.qc.FEATURES)], groups[blank]
        scores = t.np.empty(len(values))
        for name in sorted(set(ids)):
            held = ids == name
            center, scale = t.qc.location_scale(values[~held])
            scores[held] = abs((values[held] - center) / scale).max(axis=1)
        gate.update(tail=quantile, limit=float(t.np.quantile(scores, quantile, method="higher")))
    return gate


def _svm(t, cfg, x, obs, y, groups, validation=None, selected=None):
    base, seed = t.base, cfg["seed"]
    scaler = base.StandardScaler().fit(x)
    pca = base.PCA(n_components=cfg["pca_components"], random_state=seed).fit(scaler.transform(x))
    basis = t.np.stack([x[y == k].mean(0) for k in range(len(t.CLASSES))])
    pack = dict(version=t.qc.VERSION, labels=t.CLASSES, grid=t.v2.GRID, scaler=scaler, pca=pca,
                references=t.v2.unit_shapes(basis), config=cfg)
    features, errors = t.v2.project(x, pack)
    pack["recon_limit"] = float(errors.max()) + 1e-4
    threshold = cfg["dye_similarity"]
    pack["min_similarity"] = (float(t.v2.similarity(x, pack).min()) - 1e-6
                              if threshold == "auto" else threshold)
    pack["water_qc"] = _blank(t, obs, y, groups, cfg["water_quantile"])
    fs = pack["feature_scaler"] = base.StandardScaler().fit(features)
    tx = fs.transform(features)

    def fit(params):
        return base.SVC(class_weight="balanced", random_state=seed, **params).fit(tx, y)

    trials = []
    if validation is not None:
        vx, vy = validation
        vf = fs.transform(t.v2.project(vx, pack)[0])
        costs = (.1, 1., 10., 100.) if cfg["svm_c"] == "auto" else (cfg["svm_c"],)
        gammas = ("scale", .01, .1) if cfg["gamma"] == "auto" else (cfg["gamma"],)
        for c, gamma in product(costs, gammas if cfg["kernel"] == "rbf" else (None,)):
            params = dict(kernel=cfg["kernel"], C=c)
            if gamma is not None:
                params["gamma"] = gamma
            trials.append(dict(params=params, macro_f1=base.macro(vy, fit(params).predict(vf))))
        selected = max(trials, key=lambda trial: trial["macro_f1"])["params"]
    pack["classifier"] = fit(selected)
    return pack, dict(selected=selected, history=trials)


def _net(t, cfg, name, x, y, validation=None, selected=None):
    """Apply overrides locally. Keep the frozen architecture and validation tie-break."""
    base, torch = t.base, t.torch
    torch.manual_seed(cfg["seed"])
    net = base.new_net(name)
    optimizer = torch.optim.AdamW(net.parameters(), lr=cfg[name + "_lr"], weight_decay=base.WEIGHT_DECAY)
    objective = torch.nn.CrossEntropyLoss()
    features, labels = torch.from_numpy(x), torch.from_numpy(y)
    best, history = (-1., -float("inf")), []
    epochs = cfg[name + "_epochs"] if validation is not None else selected
    for epoch in range(1, epochs + 1):
        net.train()
        total = 0.
        for idx in torch.randperm(len(y)).split(cfg[name + "_batch"]):
            optimizer.zero_grad(set_to_none=True)
            loss = objective(net(features[idx]), labels[idx])
            t.check(torch.isfinite(loss), f"{name} nonfinite training loss")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 3., error_if_nonfinite=True)
            optimizer.step()
            total += loss.item() * len(idx)
        row = dict(epoch=epoch, train_loss=total / len(y))
        history.append(row)
        if validation is not None:
            vx, vy = validation
            scores = base.logits(net, vx)
            loss = float(objective(scores, torch.from_numpy(vy)))
            t.check(t.np.isfinite(loss), f"{name} nonfinite validation loss")
            f1 = base.macro(vy, scores.argmax(1).numpy())
            row.update(val_loss=loss, val_macro_f1=f1)
            if (f1, -loss) > best:
                best, selected = (f1, -loss), epoch
                state = copy.deepcopy(net.state_dict())
            if epoch - selected >= base.PATIENCE:
                break
    if validation is None:
        state = net.state_dict()
    return state, dict(selected_epoch=selected, history=history)


def _save_reload(t, worker, folder, pack, states, count, selection):
    """Write a new bundle with the precise transform used for these weights."""
    cfg = pack["config"]
    folder.mkdir()
    t.joblib.dump(pack, folder / "pca_svm.joblib", compress=3)
    for name, weights in states.items():
        t.torch.save(dict(version=t.qc.VERSION, labels=list(t.CLASSES), state=weights),
                     folder / (name + ".pt"))
    norm = "per-spectrum minmax" + (" then unit L2" if cfg["normalization"] == "l2" else "")
    spec = dict(version=t.qc.VERSION, labels=t.CLASSES, training_points=count, grid_cm_1=t.GRID,
                normalization=norm, min_similarity=pack["min_similarity"], selection=selection,
                recon_limit=pack["recon_limit"], water_qc=pack["water_qc"], config=cfg,
                sha256={p.name: worker.digest(p) for p in sorted(folder.iterdir())})
    manifest = folder / "manifest.json"
    t.save_json(manifest, spec)
    worker.verify_bundle(folder, worker.digest(manifest), count)
    return t.restore(folder)


def pipeline(worker, cfg, report):
    """Yield the same eight stages as the original workflow, writing candidates only."""
    heading = "V2.2 | Advanced candidate"
    recorded = worker.training_data()
    yield f"{heading}\n15 grids, High 300 ms. R6G, MB and DI water, 5 grids of 400 each."

    t, x, obs, y, groups, meta, parts = worker.prepare_spectra(recorded)
    t.np.random.seed(cfg["seed"])
    if cfg["normalization"] == "l2":
        # Quality statistics always come from the original count-scale spectra.
        x = x / t.np.linalg.norm(x, axis=1, keepdims=True)
        t.check(t.np.isfinite(x).all(), "Invalid L2 normalization")
    yield f"{heading}\n6,000 calibrated spectra | Normalization: {cfg['normalization']}"

    worker.split_grids(meta, parts, recorded)
    meta, sources, parts = _partition(t, cfg, meta, recorded["sources"], x)
    train, val, test = (parts[k] for k in t.base.SPLITS)
    sizes = {k: len(idx) for k, idx in parts.items()}
    out = worker.EXP / ("candidate_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex)
    out.mkdir()
    t.save_json(out / "config.json", cfg)
    t.save_csv(out / "split.csv", meta)
    yield f"{heading}\nWhole grids: {cfg['split']} | Train 3,600 | Validate 1,200 | Test 1,200"

    validation = (x[val], y[val])
    logs, states = {}, {}
    pack, logs["pca_svm"] = _svm(t, cfg, x[train], obs[train], y[train], groups[train], validation)
    choice = dict(pca_svm=logs["pca_svm"]["selected"])
    yield f"{heading}\nPCA-SVM | {cfg['pca_components']} components | {choice['pca_svm']}"
    for name in t.NAMES[1:]:
        states[name], logs[name] = _net(t, cfg, name, x[train], y[train], validation)
        choice[name] = logs[name]["selected_epoch"]
        yield f"{heading}\n{name} | Epoch {choice[name]} of {len(logs[name]['history'])} selected."

    t.save_json(out / "selection.json", logs)
    weights = _save_reload(t, worker, out / "evaluation", pack, states, len(train), choice)
    valid = worker.score(t, weights, x, obs, y, meta, val, out / "validation.csv", original=(pack, states))
    hold = worker.score(t, weights, x, obs, y, meta, test, out / "predictions.csv", original=(pack, states))
    t.save_json(out / "validation.json", valid)
    votes = " | ".join(f"{name} {row['accuracy']:.2%}" for name, row in hold["classifiers"].items())
    yield f"{heading}\nValidation: {worker.summary(valid)}\nRetrospective holdout: {votes}"

    # Refit with the validation winners, with no further hyperparameter selection.
    logs, states = {}, {}
    pack, logs["pca_svm"] = _svm(t, cfg, x, obs, y, groups, selected=choice["pca_svm"])
    for name in t.NAMES[1:]:
        states[name], logs[name] = _net(t, cfg, name, x, y, selected=choice[name])
    t.save_json(out / "refit_history.json", logs)
    weights = _save_reload(t, worker, out / "refit", pack, states, len(y), choice)
    replay = worker.score(t, weights, x, obs, y, meta, t.np.arange(len(y)), out / "training_replay.csv",
                          original=(pack, states))
    t.save_json(out / "replay_metrics.json", replay)
    hashes = dict(recorded["code_sha256"])
    for path in (Path(__file__), Path(worker.__file__)):
        hashes[path.name] = worker.digest(path)
    t.save_json(out / "metrics.json", dict(
        version=t.qc.VERSION, classes=t.CLASSES, seed=cfg["seed"], selection=choice, config=cfg,
        sources=sources, split=sizes, holdout=hold, code_sha256=hashes,
        software=dict(python=sys.version, numpy=t.np.__version__, sklearn=t.base.sklearn.__version__,
                      torch=str(t.torch.__version__)),
        interpretation="Retrospective whole-grid split. Refit includes all scans. Candidate only."))
    report.update(mode="Retrain", selection=choice, validation=valid, holdout=hold, replay=replay,
                  config=cfg, split=sizes, folder=out.relative_to(worker.ML).as_posix())
    yield (f"{heading}\nWhole grids: {cfg['split']} | Train 3,600 | Validate 1,200 | Test 1,200\n"
           f"Retrospective holdout: {worker.summary(hold)}\n{votes}\n"
           f"Full refit | In-sample replay: {worker.summary(replay)}\nLive models unchanged.\n{out}")
