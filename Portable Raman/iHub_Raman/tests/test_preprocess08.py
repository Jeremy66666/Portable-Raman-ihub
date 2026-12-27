"""08 export invariants. Run under Machine_Learning/.venv with the local V2 bundle."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from importlib.util import find_spec


@unittest.skipUnless(all(find_spec(m) for m in ("torch", "sklearn", "numpy")), "Use the Raman ML environment")
class SavedScanQC(unittest.TestCase):
    def setUp(self):
        import numpy as np
        from raman import preprocess_worker
        self.worker = preprocess_worker
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        axis = np.asarray(json.loads(Path(preprocess_worker.__file__).with_name("axis.json").read_bytes()))
        dark = 108 + np.arange(2048) % 17
        raw = dark + np.rint(20 + 1800*np.exp(-.5*((axis-520)/8)**2)).astype(int)
        saturated = raw.copy()
        saturated[500] = 65535
        self.payload = dict(shift_cm_1=axis.tolist(), dark=dark.tolist(), dark_integration_ms=100,
                            points=[raw.tolist(), dark.tolist(), saturated.tolist()],
                            metadata=[dict(xy_index=i+1, integration_ms=100) for i in range(3)],
                            session_id="raman_20261225_160417_00000000", calibration_offset=0, calibrated=False)

    def read(self, name):
        with (self.out / name).open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    def test_rejection_does_not_erase_spectrum_or_invent_signal(self):
        p = self.payload
        p["dark_utc"] = "</script><script>unsafe()</script>"
        result = self.worker.export(p, self.out)
        self.assertEqual(result["point_count"], 3)
        self.assertEqual(result["raw_counts"], p["points"][0])
        detector, aligned, qc = (self.read(name+".csv") for name in ("detector","aligned","qc"))
        self.assertEqual(len(detector), 3*2048)
        self.assertEqual(len(aligned), 1436)
        self.assertEqual(len(qc), 3)
        self.assertEqual(qc[1]["reason"], "low signal")
        self.assertEqual(qc[2]["reason"], "ADC saturation")
        self.assertEqual(detector[89]["baseline"], "")
        for row in detector:
            self.assertEqual(int(row["raw"])-int(row["dark"]), int(row["subtracted"]))
        v2 = self.worker.processing.v2
        corrected, _ = v2.correct(p["points"][0], p["dark"])
        expected = v2.align([corrected],p["shift_cm_1"])
        self.assertEqual([float(r["aligned"]) for r in aligned],expected[0].tolist())
        self.assertEqual([float(r["minmax"]) for r in aligned],result["normalized"])
        self.assertEqual(min(result["normalized"]),0)
        self.assertEqual(max(result["normalized"]),1)
        html = (self.out/"report.html").read_text(encoding="utf-8")
        self.assertNotIn("%%REPORT_DATA%%",html)
        self.assertNotIn(p["dark_utc"],html)

    def test_preview_does_not_substitute_another_point(self):
        self.payload["points"].reverse()
        result = self.worker.export(self.payload, self.out)
        self.assertEqual(result["normalized"], [])
        self.assertEqual(result["aligned_shift"], [])
        self.assertEqual({r["point"] for r in self.read("aligned.csv")},{"3"})
        with self.assertRaises(FileExistsError):
            self.worker.export(self.payload, self.out)

    def test_unordered_points_are_rejected(self):
        self.payload["metadata"][1]["xy_index"] = 3
        with self.assertRaisesRegex(ValueError, "index mismatch"):
            self.worker.export(self.payload, self.out)
