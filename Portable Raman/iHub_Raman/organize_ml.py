"""Build a non-destructive, indexed working copy of the archived Raman code."""
from pathlib import Path
import csv
import hashlib

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "Portable_Raman_Reference_Data"
SOURCE = ARCHIVE / "Research_20261027" / "Analysis"
OUTPUT = ROOT / "Machine_Learning"
WEIGHTS = {
    "_CNN_raman_v3_mixture/models/cnn_mixture.pt": "cnn",
    "_ViT1D_raman_v2_mixture/models/vit1d_mixture.pt": "transformer",
    "_PCA_SVM_v7_target_only_pca3/meta.json": "pca_svm",
    **{f"_PCA_SVM_v5_dual_minmax_raw/{name}_raw.joblib": "pca_svm"
       for name in ("mix_scaler", "mix_pca", "ovr_scaler", "ovr_svms")},
}


def destination(rel):
    if rel.parts[0] == "figure4_benchmark":
        if len(rel.parts) == 2:
            return Path("benchmark") / rel.name
        return None
    model = WEIGHTS.get(rel.as_posix().removeprefix("Training/"))
    if model:
        return Path("models") / model / rel.name
    if rel.suffix not in {".py", ".ipynb", ".m"} and not rel.name.endswith("_body.txt"):
        return None
    name = rel.name.lower()
    section = "shared"
    for tag, folder in (("cnn", "cnn"), ("svm", "pca_svm"), ("transformer", "transformer")):
        if tag in name:
            section = folder
            break
    if rel.parts[0] == "model_replacements_20260921":
        group = "inference"
    elif len(rel.parts) == 2 and rel.parts[0] == "Training":
        group = "training"
    else:
        group = "variants" if section != "shared" else "utilities"
    return Path("source") / section / group / rel.name


def copy_verified():
    with (ARCHIVE / "File_Index.csv").open(encoding="utf-8-sig", newline="") as fp:
        hashes = {row["Location from Portable Raman"]: row["SHA256"] for row in csv.DictReader(fp)}
    entries = []
    for source in sorted(SOURCE.rglob("*")):
        if not source.is_file():
            continue
        rel = source.relative_to(SOURCE)
        target = destination(rel)
        if target is None:
            continue
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest().upper()
        if digest != hashes.get("Reference_Data/" + source.relative_to(ARCHIVE).as_posix()):
            raise ValueError(f"Unverified archive file: {rel}")
        path = OUTPUT / target
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if path.read_bytes() != data:
                raise FileExistsError(f"Keep local edits. Resolve conflict at {path}.")
        else:
            with path.open("xb") as fp:
                fp.write(data)
        entries.append((target.as_posix(), source.relative_to(ROOT).as_posix(), digest))
    if sum(row[0].startswith("models/") for row in entries) != len(WEIGHTS):
        raise ValueError("Missing model files in the research archive.")
    with (OUTPUT / "index.csv").open("w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp)
        writer.writerow(["Working copy", "Original relative to Portable Raman", "SHA256"])
        writer.writerows(sorted(entries))
    print(f"Verified {len(entries)} files in {OUTPUT}")


if __name__ == "__main__":
    copy_verified()
