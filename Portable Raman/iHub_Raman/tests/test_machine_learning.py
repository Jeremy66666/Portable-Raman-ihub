import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from raman.ihub import MachineLearning, MLRequest, schema, SERVICES
from raman import machine_learning as ml
from raman.capabilities import CAPABILITIES, ML_SERVICE


class SavedSpectraTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sid = "raman_20261027_090001_aa22cc33"
        self.folder = self.root / self.sid
        self.folder.mkdir()
        self.save("completion", status="COMPLETED", point_count=2)
        self.save("dark", integration_ms=100, counts=[10]*2048)
        for i in (1, 2):
            self.save(f"point_{i:04d}", phase="point", xy_index=i,
                      integration_ms=100, counts=[10+i]*2048)

    def save(self, name, **record):
        record.update(simulated=False, session_id=self.sid)
        (self.folder / (name + ".json")).write_text(json.dumps(record))

    def test_schema(self):
        doc = schema(MachineLearning)
        self.assertEqual(SERVICES[MachineLearning].service, ML_SERVICE)
        self.assertEqual(set(doc["capabilities"]["Machine_Learning"]["endpoints"]),
                         {"pca_svm", "cnn", "transformer"})
        self.assertEqual(len(set(h.service for h in SERVICES.values())), 3)
        with self.assertRaises(ValidationError):
            MLRequest(session_id="../secret")
        with self.assertRaises(ValidationError):
            MLRequest(session_id=self.sid, power="HIGH")

    @patch("raman.machine_learning.subprocess.run")
    def test_exact_measurement_only(self, run):
        for sid in ("", "../"+self.sid, self.sid[:-1]+"4"):
            with self.assertRaises(ValueError):
                ml.predict("cnn", self.root, sid)
        self.save("point_0002", phase="point", xy_index=2, integration_ms=200, counts=[12]*2048)
        with self.assertRaises(ValueError):
            ml.predict("pca_svm", self.root, self.sid)
        self.save("incomplete", status="LASER_FAULT")
        with self.assertRaises(ValueError):
            ml.predict("cnn", self.root, self.sid)
        run.assert_not_called()

    @patch("raman.machine_learning.subprocess.run")
    def test_independent_targets_and_points(self, run):
        run.return_value.stdout = json.dumps([dict(scores=[0.4, 0.9, 0.2], reason=""),
                                              dict(scores=None, reason="low signal")])
        capability = MachineLearning(SimpleNamespace(data=self.root))
        for model in CAPABILITIES["Machine_Learning"]:
            result = getattr(capability, model)(MLRequest(session_id=self.sid))
            self.assertEqual(run.call_args.args[0][-1], model)
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), [[1]*2048, [2]*2048])
            self.assertEqual(result.points[0].candidates, ["R6G", "Methylene Blue"])
            self.assertEqual(result.points[1].scores, [])
            self.assertIn("REJECTED (low signal)", result.message)
            self.assertEqual(result.session_id, self.sid)
        self.assertEqual(len(list(self.folder.iterdir())), 4)

    @patch("raman.machine_learning.subprocess.run")
    def test_missing_scores_fail(self, run):
        run.return_value.stdout = "[]"
        with self.assertRaisesRegex(ValueError, "result count"):
            ml.predict("transformer", self.root, self.sid)

    def test_fixed_integration_grid_and_incomplete_focus(self):
        self.save("dark", counts=[10]*2048)
        for i in (1, 2):
            self.save(f"point_{i:04d}", phase="point", xy_index=i, counts=[10+i]*2048)
        self.assertEqual(ml.read_frames(self.root, self.sid), [[1]*2048, [2]*2048])
        self.save("completion", status="COMPLETED", point_count=2, zero_search={})
        with self.assertRaises(ValueError):
            ml.read_frames(self.root, self.sid)
