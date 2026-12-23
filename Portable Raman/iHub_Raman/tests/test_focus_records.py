"""Optional regression checks on unmodified detector records from this station."""
import json
import os
from pathlib import Path
import unittest

from raman import focus
from raman.workflow import AXIS, focus_trace_row


class RecordedSpectra(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ.get("RAMAN_RECORDS", Path(__file__).resolve().parents[2]/"sessions"))

    def library(self, name):
        dark_file = self.base / f"dark_{name}.txt"
        database = self.base / f"Database_{name}.txt"
        if not dark_file.is_file() or not database.is_file():
            self.skipTest("Local reference files unavailable.")
        rows = [line.split() for line in dark_file.read_text().splitlines()[4:] if line.strip()]
        self.assertEqual([float(r[1]) for r in rows], AXIS)
        dark = [int(r[2]) for r in rows]
        results = []
        for line in database.read_text().splitlines():
            pixels = line.partition("Image Data ")[2].split()
            if len(pixels) != len(AXIS):
                continue
            raw = [int(p, 16) for p in pixels]
            if max(raw) < 65535:
                results.append(focus.measure(AXIS, raw, dark))
        return results

    def test_measured_bands(self):
        a, b = self.library("r6g"), self.library("mythylene_blue")
        for records in (a, b):
            self.assertGreater(len(records), 100)
            for spectrum in records:
                self.assertTrue(spectrum.detected)
                self.assertTrue(0 < spectrum.score < 100)
                self.assertGreater(spectrum.area, 0)
                json.dumps(spectrum.summary(), allow_nan=False)
        # Spectral agreement only. The old library has no verified Z positions.
        self.assertGreater(focus.similarity(a[0], a[1]), focus.similarity(a[0], b[0]))
        self.assertFalse(focus.confirmation(a[0], a[1], b[0])["confirmed"])

    def test_unconfirmed_z_record(self):
        folder = self.base / os.environ.get("RAMAN_Z_RECORD", "archived_z_search")
        if not folder.is_dir():
            self.skipTest("Original partial Z sweep unavailable.")
        dark = json.loads((folder/"dark.json").read_text(encoding="utf-8"))
        self.assertIs(dark["simulated"], False)
        self.assertEqual(dark["shift_cm_1"], AXIS)
        observed = []
        for path in sorted(folder.glob("focus_*.json")):
            frame = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(frame["simulated"], False)
            spectrum = focus.measure(AXIS, frame["counts"], dark["counts"])
            row = focus_trace_row(path.name, dict(frame, focus_mode=focus.MODE,
                                                  focus_metrics=spectrum.summary()))
            self.assertFalse(row["detected"])
            observed.append((row["z_mm"], spectrum))
        self.assertEqual(len(observed), 108)
        with self.assertRaisesRegex(RuntimeError, "no supported peak"):
            focus.choose(observed, coarse=True)
