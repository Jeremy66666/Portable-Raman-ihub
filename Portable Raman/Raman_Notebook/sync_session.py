"""Copy a validated, completed local scan to the Raman ML user's private Jupyter storage."""
import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "iHub_Raman"))
from raman.machine_learning import read_frames
from raman.transfer import SESSION_ID

MODULES = ("__init__.py", "ml_v2.py", "ml_infer.py", "baseline_models.py", "ml_baselines.py",
           "benchmark_raman/__init__.py", "benchmark_raman/DeepCNN.py",
           "benchmark_raman/RamanFormer.py", "benchmark_raman/LICENSE")
WEIGHTS = ("pca_svm_v2_1/model.joblib", "literature_v1/pca_svm.joblib",
           "literature_v1/deepcnn.pt", "literature_v1/ramanformer.pt")
BUNDLE = [Path("iHub_Raman/raman") / p for p in MODULES] + [
    Path("Machine_Learning/models") / p for p in WEIGHTS]

# The receiver only writes new files under the private Raman directory.
RECEIVE = """
from pathlib import Path
import hashlib, json, os, sys
os.umask(0o077)
base = Path.home() / 'work/.raman-ml'
if not (base/'env/pyvenv.cfg').is_file() or base.is_symlink():
    raise SystemExit('Install the private Raman environment first.')
stream = sys.stdin.buffer
for line in iter(stream.readline, b''):
    name, n, digest = json.loads(line)
    target = base/name
    if not target.resolve().is_relative_to(base) or target.is_symlink():
        raise ValueError(name)
    data = stream.read(n)
    if len(data) != n or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('Input corrupted')
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            raise ValueError('Existing snapshot differs. Kept original: ' + name)
    else:
        with target.open('xb') as f:
            f.write(data)
print('Raman files verified in', base)
"""

def user_container():
    names = subprocess.check_output(["docker","ps","--filter",
        "ancestor=quay.io/jupyterhub/singleuser:5.4.2","--format","{{.Names}}"], text=True)
    names = [n for n in names.splitlines() if n.startswith("jupyter-")]
    if len(names) != 1 or names[0] != "jupyter-dev-2euser-40example-2ecom":
        sys.exit("Check the iHub user server before copying measurements.")
    return names[0]


def send(files):
    buffer = io.BytesIO()
    for relative, data in files:
        key = Path(relative).as_posix()
        buffer.write(json.dumps([key,len(data),sha256(data).hexdigest()]).encode() + b"\n")
        buffer.write(data)
    subprocess.run(["docker","exec","-i",user_container(),"python","-I","-B","-c",RECEIVE],
                   input=buffer.getvalue(),check=True)


def snapshot(sid, reference=None):
    sessions = ROOT / "sessions"
    if sid == "latest":
        sid = max((p.name for p in sessions.iterdir() if SESSION_ID.fullmatch(p.name)
                   and (p / "completion.json").is_file() and not (p / "incomplete.json").exists()),
                  default="")
    payload = read_frames(sessions, sid, v2=True)
    metrics = []
    for meta in payload["metadata"]:
        path = sessions / sid / f"point_{meta['xy_index']:04d}.json"
        entry = json.loads(path.read_bytes()).get("focus_metrics") or {}
        metrics.append({k:entry.get(k) for k in ("strongest_cm_1","snr")})
    payload["metrics"] = metrics
    files = []
    if reference:
        path = ROOT / "Machine_Learning/comparisons" / reference
        if path.parent != ROOT / "Machine_Learning/comparisons" or path.name != reference:
            raise ValueError("Supply only the comparison filename.")
        data = path.read_bytes()
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
        if not rows or any(row["session_id"] != sid for row in rows):
            raise ValueError("Reference and measurement differ.")
        files.append((f"references/{sid}.csv",data))
    versions = {rel.as_posix():sha256((ROOT/rel).read_bytes()).hexdigest() for rel in BUNDLE}
    payload["bundle"] = versions
    encoded = json.dumps(payload,ensure_ascii=True,allow_nan=False,separators=(",",":")).encode()
    files.append((f"sessions/{sid}.json",encoded))
    print(f"{sid} | {len(metrics)} point(s) | snapshot SHA-256 {sha256(encoded).hexdigest()}")
    return files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", help="Completed session folder name, or latest")
    parser.add_argument("--reference", help="Optional Campaign CSV filename in Machine_Learning/comparisons")
    parser.add_argument("--install-files", action="store_true", help="Also install the ML code and model snapshot")
    options = parser.parse_args()
    samples = snapshot(options.session, options.reference)
    sources = []
    if options.install_files:
        sources = [(rel,(ROOT/rel).read_bytes()) for rel in BUNDLE]
    send(sources + samples)
