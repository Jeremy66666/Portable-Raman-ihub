"""Contract, routing and data isolation checks. No devices, broker or training required."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from intersect_sdk import IntersectCapabilityError
from pydantic import ValidationError
from raman.ihub import MachineLearning, PureRequest, PureComparisonRequest
from raman import ml_pure as pure
from make_pure_campaign import document


class PureTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / "sessions"
        self.sid = "New scan 3"
        (self.base / "Machine_Learning").mkdir()
        (self.root / self.sid).mkdir(parents=True)
        self.app = MachineLearning(SimpleNamespace(data=self.root))
        self.data = dict(calibrated=True, calibration_offset=6.21, shift_cm_1=[330],
                         points=[[4], [5]], dark=[1],
                         metadata=[dict(power="HIGH", integration_ms=300, xy_index=i,
                                        position_mm=dict(X=i, Y=2, Z=3)) for i in (1, 2)])
        self.read = self.enterContext(patch.object(pure.ml, "read_frames", return_value=self.data))
        self.worker = self.enterContext(patch.object(pure.ml, "_run_worker"))

    def response(self, names):
        labels = {n: pure.LABELS[i] for i, n in enumerate(names)}
        return dict(version=pure.VERSION, rows=[dict(reason="", labels=labels),
                                                dict(reason="outside support", labels=labels)])

    def test_all_six_names_use_pure_and_screen_reviews(self):
        for name, model in pure.ALIASES.items():
            self.worker.return_value = self.response([model])
            out = getattr(self.app, name)(PureRequest(session_id=self.sid))
            self.assertEqual(out.targets, list(pure.LABELS))
            self.assertEqual(out.points[0].candidates, ["R6G"])
            self.assertEqual(out.points[0].scores, [])
            self.assertEqual(out.points[1].candidates, [])
            self.assertEqual(out.points[1].reason, "outside support")
            op, inputs, file = self.worker.call_args.args
            self.assertEqual((op, file.name), (model, "ml_pure_worker.py"))
            self.assertEqual(set(inputs[0]), {"shift_cm_1", "points", "dark"})

    def test_single_scan_csv_and_wrong_inputs(self):
        self.worker.return_value = self.response(pure.MODELS)
        out = self.app.pure_compare(PureComparisonRequest(session_id=self.sid))
        self.assertEqual((out.point_count, out.rejected), (2, 1))
        self.assertFalse(list((self.root / self.sid).iterdir()))
        with (self.base / out.report_file).open(encoding="utf-8-sig") as f:
            a, b = csv.DictReader(f)
        self.assertEqual(a["transformer_screened"], "DI_Water")
        self.assertEqual(b["cnn_screened"], "REVIEW")
        self.assertEqual(b["cnn"], "Methylene_Blue")
        self.worker.reset_mock()
        for power, ms, cal in [("LOW", 300, True), ("HIGH", 100, True), ("HIGH", 300, False)]:
            self.data["metadata"][0].update(power=power, integration_ms=ms)
            self.data["calibrated"] = cal
            with self.assertRaisesRegex(IntersectCapabilityError, "High 300"):
                self.app.pure_compare(PureComparisonRequest(session_id=self.sid))
        self.worker.assert_not_called()

    def test_database_selection_and_no_path_input(self):
        sid = pure.GRIDS[1]
        database = self.base / "Data_Base" / "Methylene_Blue" / sid
        database.mkdir(parents=True)
        self.assertEqual(pure.select(self.root, sid), database)
        (self.root / sid).mkdir()
        for value in [sid, "latest", "", "../bad", "CON", "@reference"]:
            with self.assertRaises(ValueError):
                pure.select(self.root, value)
        with self.assertRaises(ValidationError):
            PureComparisonRequest(session_id="../elsewhere")
        with self.assertRaises(ValidationError):
            PureComparisonRequest(session_id=self.sid, power="HIGH")
        with self.assertRaises(IntersectCapabilityError):
            self.app.pure_compare(PureComparisonRequest())
        self.worker.assert_not_called()

    def test_campaign_contains_only_analysis_and_text(self):
        meta = dict(name="Machine_Learning", service_id=3, broker_id=2,
                    endpoints_schema={"endpoints": {"pure_compare": {}}})
        doc = document("2", meta)
        group, = doc["task_groups"]
        action, text = group["tasks"]
        self.assertEqual(action["operation_id"], "pure_compare")
        self.assertEqual(action["manual_input_values"], {"session_id": "@reference"})
        self.assertEqual(text["task_dependencies"], [action["id"]])
        mapping = text["manual_input_values"]["__visualization_config"]["input_mappings"]["text"]
        self.assertEqual(mapping, {"sourceNodeId": action["id"], "sourcePath": "message"})
