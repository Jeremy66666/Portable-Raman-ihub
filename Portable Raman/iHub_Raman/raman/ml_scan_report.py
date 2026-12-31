"""Local, point-level audit for Raman Analysis. Pure labels are never mixture labels."""
import csv
from datetime import datetime
import hashlib
import json
from math import isfinite
from pathlib import Path
from threading import Lock
from uuid import uuid4

from . import ml_pure as pure
from .ml_benchmark import ratio

VERSION = "six20-pooled-v1"
MIX_SET = "@mix5"
MIX_SCANS = tuple(f"R6G_0.5mM_MB_0.5mM_Test_Data_High_300ms_10x10_2026_12_30_{i:02}"
                  for i in range(1, 6))
SCORES = ("window_R6G", "window_MB", "shape_R6G", "shape_MB")


def mixture_selection(root, entries):
    if any(label != "Unknown" for _, label in entries) or any(s for s, _ in entries[1:]):
        raise ValueError("Use @mix5 alone with Unknown labels.")
    for sid in MIX_SCANS:
        if pure.select(root, sid).parent != root.parent / "Test_Data" / "R6G_MB":
            raise ValueError("The five original R6G + MB test grids are required.")
    # Selection is not a label. The worker receives only counts, dark and axis.
    return tuple((sid, "") for sid in MIX_SCANS)


def merge(rows, reply):
    if (reply.get("version") != VERSION or not isinstance(reply.get("rows"), list)
            or len(rows) != len(reply["rows"]) or not rows):
        raise ValueError("Invalid mixture release or point count.")
    for row, call in zip(rows, reply["rows"], strict=True):
        reason = call.get("reason")
        if (not isinstance(reason, str) or bool(reason) != (not row["cnn"])
                or (reason and reason != row["screening"])
                or (not reason and (any(type(call.get(k)) is not bool for k in ("both", "window_both"))
                                    or not all(type(call.get(k)) in (float, int) and isfinite(call[k])
                                               for k in SCORES)))):
            raise ValueError("Invalid mixture score or conflicting input QC.")
        row.update(detector=VERSION, excluded=reason, both="" if reason else int(call["both"]),
                   window_both="" if reason else int(call["window_both"]))
        row.update({k: "" if reason else call[k] for k in SCORES})
        for key in pure.MODELS:
            row[key + "_result"] = ("EXCLUDED" if reason else "R6G+MB" if call["both"]
                                    else row[key + "_screened"])


def counts(rows, key):
    return " / ".join(str(sum(r[key] == c for r in rows)) for c in pure.LABELS)


class ScanReport:
    """Keep only small summaries between endpoints. All lanes must see identical inputs."""
    def __init__(self, root, pairs):
        self.root, self.pairs = root, pairs
        self.lock = Lock()
        self.digest = None
        self.prefix = "analysis_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8]
        self.header, self.models = "", {}

    def check(self, batches):
        digest = hashlib.sha256(json.dumps(batches, allow_nan=False).encode("ascii")).digest()
        if self.digest is not None and self.digest != digest:
            raise ValueError("Scan data changed between models. Run input_data again.")
        self.digest = digest

    def save(self, suffix, rows):
        folder = self.root.parent / "Machine_Learning" / "comparisons"
        try:
            pure._safe_dir(folder.parent)
            folder.mkdir(exist_ok=True)
            pure._safe_dir(folder)
            name = self.prefix + suffix + ".csv"
            with (folder / name).open("x", encoding="utf-8-sig", newline="") as out:
                writer = csv.DictWriter(out, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            return name
        except OSError as exc:
            raise ValueError("Cannot write Raman comparison file.") from exc

    def analyze(self, key):
        with self.lock:
            if not self.models:
                self._compute()
            return self.models[key]

    def _compute(self):
        reply = {}
        def screen(batches):
            self.check(batches)
            reply.update(pure.ml._run_worker(VERSION, batches, Path(__file__).with_name("ml_mixture.py")))

        rows, _ = pure._analyze(self.root, self.pairs[0][0], pure.PURE_COMPARE,
                                selected=list(self.pairs), on_batches=screen)
        merge(rows, reply)
        valid = [r for r in rows if not r["excluded"]]
        header = [f"R6G + MB | shared screen | {VERSION}",
                  f"Both detected {ratio(sum(r['both'] for r in valid), len(valid))}",
                  f"Window only {ratio(sum(r['window_both'] for r in valid), len(valid))}",
                  f"Excluded {len(rows)-len(valid)}/{len(rows)} | Pure QC {rows[0]['qc_version']}"]
        parts = [[r for r in rows if r["session"] == sid] for sid, _ in self.pairs]
        preset = tuple(s for s, _ in self.pairs) == MIX_SCANS
        if preset and any(len(p) != 100 for p in parts):
            raise ValueError("Expected five complete 100-point grids.")
        for i, part in enumerate(parts, 1):
            ok = [r for r in part if not r["excluded"]]
            name = f"Grid {i:02}" if preset else part[0]["source"] + " | " + part[0]["session"]
            header.append(f"{name} | Both {sum(r['both'] for r in ok)}/{len(ok)} | Excluded {len(part)-len(ok)}")
        header.append("Raw pure votes | R6G / MB / DI Water")
        models = {}
        for name in pure.MODELS:
            lines = [f"{pure.DISPLAY[name]}   {counts(rows, name)}"]
            for (sid, truth), part in zip(self.pairs, parts, strict=True):
                if not preset:
                    scored = [r for r in part if r[name] and truth]
                    acc = ratio(sum(r[name] == truth for r in scored), len(scored))
                    review = sum(r["screening"] != "PASS" for r in part)
                    lines.append(f"{sid} | {counts(part, name)} | Raw accuracy {acc} | Joint review {review}/{len(part)}")
            models[name] = "\n".join(lines)
        self.filename = self.save("", rows)
        self.header = "\n".join(header)
        self.models = models

    def baseline(self, fn, key, title):
        with self.lock:
            rows = fn(self.root, self.pairs, key, on_batches=self.check)
            name = self.save("_baseline_" + key, rows)
            lines = [f"{title}   {counts(rows, key)}"]
            for i, (sid, truth) in enumerate(self.pairs, 1):
                part = [r for r in rows if r["session"] == sid]
                scored = [r for r in part if truth and r[key]]
                acc = ratio(sum(r[key] == truth for r in scored), len(scored))
                label = (f"Grid {i:02}" if tuple(s for s, _ in self.pairs) == MIX_SCANS
                         else f"{part[0]['source']} | {sid}")
                lines.append(f"{label} | {counts(part, key)} | Invalid {sum(not r[key] for r in part)}"
                             + (f" | Raw accuracy {acc}" if truth else ""))
            return "\n".join(lines + [name])

