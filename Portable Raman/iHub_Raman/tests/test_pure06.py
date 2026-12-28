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
        labels = {n: pure.LABELS[0] for n in names}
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
        self.assertEqual(a["transformer_screened"], "R6G")
        self.assertEqual(b["cnn_screened"], "REVIEW")
        self.assertEqual(b["cnn"], "R6G")
        self.assertEqual(b["ground_truth"], "")
        self.assertIn("Accuracy N/A", out.message)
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
        self.assertEqual(action["manual_input_values"], {"session_id": ""})
        self.assertEqual(text["task_dependencies"], [action["id"]])
        mapping = text["manual_input_values"]["__visualization_config"]["input_mappings"]["text"]
        self.assertEqual(mapping, {"sourceNodeId": action["id"], "sourcePath": "message"})

    def test_manual_batch_and_per_model_diagnostics(self):
        for sid in ("blue", "water"):
            (self.root / sid).mkdir()
        data = []
        for label in pure.LABELS:
            data.extend([dict(reason="", labels=dict.fromkeys(pure.MODELS, label)) for _ in range(2)])
        data[2] = dict(reason="model disagreement", labels=dict(
            pca_svm="DI_Water", cnn="Methylene_Blue", transformer="Methylene_Blue"),
            individual=dict(pca_svm="span_counts", cnn="PASS", transformer="PASS"))
        data[4] = dict(reason="ADC saturation", labels={})
        self.worker.return_value = dict(version=pure.VERSION, rows=data)
        out = self.app.pure_compare(PureComparisonRequest(
            session_id=self.sid, truth="R6G", session_id_2="blue", truth_2="MB",
            session_id_3="water", truth_3="DI Water"))
        self.assertEqual((out.point_count, out.rejected), (6, 2))
        self.worker.assert_called_once()
        self.assertEqual(len(self.worker.call_args.args[1]), 3)
        for batch in self.worker.call_args.args[1]:
            self.assertEqual(set(batch), {"shift_cm_1", "points", "dark"})
        point_file = self.base / out.report_file
        with point_file.open(encoding="utf-8-sig") as f:
            raw = list(csv.DictReader(f))
        self.assertEqual(raw[2]["cnn_screened"], "REVIEW")
        self.assertEqual(raw[2]["cnn_qc"], "PASS")
        self.assertEqual(raw[2]["ground_truth"], "Methylene_Blue")
        self.assertEqual(raw[4]["cnn_correct"], "")
        with point_file.with_name(point_file.stem + "_summary.csv").open(encoding="utf-8-sig") as f:
            metrics = list(csv.DictReader(f))
        self.assertEqual(len(metrics), 12)
        self.assertEqual([r["raw_accuracy_pct"] for r in metrics[:3]], ["80.0","100.0","100.0"])
        self.assertEqual([r["model_qc_rejected"] for r in metrics[:3]], ["2","1","1"])
        self.assertEqual(metrics[0]["joint_rejected"], "2")

    def test_inline_folder_catalog(self):
        from hashlib import sha256
        from raman.ml_picker import catalog
        import json
        folder = self.root / self.sid
        marker = dict(status="COMPLETED", simulated=False, session_id=self.sid,
                      laser="HIGH", plan={"integration_ms":300}, calibration={"offset":1})
        (folder/"completion.json").write_text(json.dumps(marker))
        (folder/"dark.json").write_text("{}")
        digest = sha256((folder / "completion.json").read_bytes()).hexdigest()
        self.assertEqual(catalog(self.root), {"sessions": [self.sid], "database": [],
                                              "completion_sha256": {self.sid: digest}})
        other = self.base / "Data_Base" / "R6G" / self.sid
        other.mkdir(parents=True)
        self.assertEqual(catalog(self.root)["completion_sha256"], {})
        other.rmdir()
        (folder/"incomplete.json").write_text("{}")
        self.assertEqual(catalog(self.root)["sessions"], [])
        self.assertEqual(catalog(self.root)["completion_sha256"], {})
        (folder/"incomplete.json").unlink()
        marker["plan"]["integration_ms"]=100
        (folder/"completion.json").write_text(json.dumps(marker))
        self.assertEqual(catalog(self.root)["sessions"], [])
        self.assertEqual(catalog(self.root)["completion_sha256"], {})
        with self.assertRaises(ValidationError):
            PureComparisonRequest(session_id="@browse")
        self.worker.assert_not_called()

    def test_reject_duplicates_outside_and_bad_truth(self):
        for entries in ([(self.sid,"MB"),(self.sid,"R6G")], [("../files","")],
                        [(self.sid,"")]*4, [("","MB")], [(self.sid,"BAD")]):
            with self.assertRaises(ValueError):
                pure.selection(self.root,entries)
        with self.assertRaises(ValidationError):
            PureComparisonRequest(session_id=self.sid,session_id_2="../files")
        with self.assertRaises(IntersectCapabilityError):
            self.app.pure_compare(PureComparisonRequest(session_id="@reference", truth="MB"))
        self.worker.assert_not_called()

    def test_mixed_replay_and_new_are_not_pooled(self):
        (self.root/pure.GRIDS[0]).mkdir()
        self.worker.return_value = dict(version=pure.VERSION,rows=self.response(pure.MODELS)["rows"]*2)
        result = self.app.pure_compare(PureComparisonRequest(
            session_id=pure.GRIDS[0], truth="R6G", session_id_2=self.sid, truth_2="MB"))
        self.assertIn("Training replay | 2 spectra",result.message)
        self.assertIn("Other scans | 2 spectra",result.message)
        self.assertNotIn("Accuracy 2/4",result.message)
