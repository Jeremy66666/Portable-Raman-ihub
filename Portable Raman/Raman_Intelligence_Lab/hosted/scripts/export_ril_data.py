"""Export just the 15 frozen V2.2 grids into the separate, private Raman site."""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import csv
import gzip
import hashlib
import json
import struct
import sys

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE.parent))
import lab_data as lab
import numpy as np

DEST = HERE / "private-export" / "data"


def encode(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


def check(valid, description):
    if not valid:
        raise ValueError(description)


def checked_record(path, expected):
    lab._plain(path)
    data = path.read_bytes()
    check(hashlib.sha256(data).hexdigest() == expected, path.name)
    record = json.loads(data)
    check(record["simulated"] is False, path.name)
    return record["counts"]


dark_counts = lru_cache(maxsize=32)(checked_record)


def as_bytes(values, dtype):
    packed = np.asarray(values, dtype=dtype)
    check(np.array_equal(values, packed), f"Non-exact {dtype} conversion")
    return packed.tobytes()


def export_scan(scan, rows, digest):
    sid = scan["id"]
    folder = lab.DATABASE / scan["label"] / sid
    mapping = lab.mapping(sid)
    raw_rows, baseline_rows, dark_rows, dark_idx, metadata = [], [], [], [], []
    check(len(mapping["points"]) == scan["points"] == 400, sid)
    check(sum(p["replacement"] for p in mapping["points"]) == scan["replacements"], sid)
    for n, pos in enumerate(mapping["points"], 1):
        row = rows[sid, n]
        check(row["label"] == scan["label"] and row["split"] == scan["split"], sid)
        frame = folder / f"point_{n:04d}.json"
        dark = lab.ROOT / row["dark_file"]
        check(lab.ROOT / row["file"] == frame, sid)
        check(dark.parent == folder and dark.name in {"dark.json", "dark_2.json"}, sid)
        spec = lab.spectrum(sid, n)
        check(spec["raw"] == checked_record(frame, row["sha256"]), frame.name)
        check(spec["dark"] == dark_counts(dark, row["dark_sha256"]), dark.name)
        check(all(spec["metadata"][k] == v for k, v in pos.items()), frame.name)
        check(pos["point"] == n and pos["maximum"] == int(row["raw_max"]), frame.name)
        check(all(float(row[a + "_mm"]) == pos[a] for a in "xyz"), frame.name)
        if n == 1:
            axis = spec["x"]
            grid = spec["grid"]
            check((len(axis), len(grid)) == (2048, 1436), sid)
        check(spec["x"] == axis and spec["grid"] == grid, sid)
        check(len(spec["raw"]) == len(spec["dark"]) == len(axis), frame.name)
        check(len(spec["baseline_corrected"]) == len(spec["normalized"]) == len(grid), frame.name)
        check(spec["metadata"]["eligible"], frame.name)
        raw = as_bytes(spec["raw"], "<u2")
        dark_data = as_bytes(spec["dark"], "<u2")
        baseline = as_bytes(spec["baseline_corrected"], "<f4")
        if dark_data not in dark_rows:
            dark_rows.append(dark_data)
        dark_idx.append(dark_rows.index(dark_data))
        raw_rows.append(raw)
        baseline_rows.append(baseline)
        metadata.append(spec["metadata"])
        for block in [as_bytes(axis, "<f8"), raw, dark_data, as_bytes(spec["corrected"], "<i4"),
                      as_bytes(grid, "<u2"), baseline, as_bytes(spec["normalized"], "<f4")]:
            digest.update(block)
    header = dict(mapping=mapping, metadata=metadata, dark_idx=dark_idx,
                  dark_count=len(dark_rows), x=axis, grid=grid)
    head = encode(header)
    check(json.loads(head) == header, "Header mismatch")
    payload = struct.pack("<4sI", b"RIL1", len(head)) + head + b"".join(dark_rows + raw_rows + baseline_rows)
    out = DEST / (sid + ".bin")
    out.write_bytes(gzip.compress(payload, compresslevel=5, mtime=0))
    check(gzip.decompress(out.read_bytes()) == payload, "Archive mismatch")
    print(sid, out.stat().st_size, flush=True)
    return out.stat().st_size


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    check(DEST.resolve() == DEST, 'Cannot export through a redirected directory.')
    catalog = [scan for scan in lab.catalog() if scan["training"]]
    check(len(catalog) == 15 and Counter(s["label"] for s in catalog) ==
          {"DI_Water": 5, "Methylene_Blue": 5, "R6G": 5}, "Wrong dataset")
    with (lab.RELEASE / "training_replay.csv").open(encoding="utf-8-sig", newline="") as f:
        replay = list(csv.DictReader(f))
    rows = {(row["session"], int(row["point"])): row for row in replay}
    check(len(rows) == len(replay) == 6000, "Wrong replay set")
    digest = hashlib.sha256()
    total = sum(export_scan(scan, rows, digest) for scan in catalog)
    (DEST / "catalog.json").write_bytes(encode(catalog))
    print("Bytes", total, "Spectra", len(rows), "All array SHA256", digest.hexdigest())


if __name__ == "__main__":
    main()
