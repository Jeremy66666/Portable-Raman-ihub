import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from intersect_sdk import IntersectCapabilityError
from pydantic import ValidationError

from raman.ihub import MachineLearning, MLRequest, MLResult, schema, SERVICES
from raman import machine_learning as ml
from raman import calibration
from raman.capabilities import BASELINES, CAPABILITIES, ML_SERVICE


class SavedSpectraTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sessions"
        self.root.mkdir()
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
                         {"pca_svm", "pca_svm_v2", "cnn", "transformer", "cnn_v2", "transformer_v2", "baseline_cnn",
                          "baseline_pca_svm", "baseline_ramanformer", "baseline_compare", "preprocess_spectra",
                          "pure_compare", "training_data", "prepare_spectra", "split_grids", "fit_pca_svm",
                          "fit_cnn", "fit_transformer", "test_holdout", "refit_all",
                          "input_data", "train_models", "analysis_pca_svm", "analysis_cnn",
                          "analysis_transformer", "baseline_svm", "baseline_deepcnn", "baseline_transformer"})
        self.assertEqual(set(doc["capabilities"]["Machine_Learning"]["endpoints"]),
                         CAPABILITIES["Machine_Learning"])
        self.assertEqual(len(set(h.service for h in SERVICES.values())), 3)
        with self.assertRaises(ValidationError):
            MLRequest(session_id="../secret")
        with self.assertRaises(ValidationError):
            MLRequest(session_id=self.sid, power="HIGH")

    @patch("raman.preprocess_report.preprocess_spectra")
    def test_preprocess_saved_session(self, export):
        export.return_value = dict(session_id=self.sid, point_count=2, accepted=1, rejected=1,
                                   report_folder="Machine_Learning/reports/test",
                                   message="1 of 2 accepted", raw_shift=[331., 333.],
                                   raw_counts=[210., 570.], aligned_shift=[332.], normalized=[0.8])
        app = MachineLearning(SimpleNamespace(data=self.root))
        result = app.preprocess_spectra(MLRequest(session_id=self.sid))
        export.assert_called_once_with(self.root, self.sid)
        self.assertEqual(result.model_dump(), export.return_value)
        export.return_value.update(accepted=0, rejected=2, aligned_shift=[], normalized=[],
                                   message="0 of 2 accepted")
        rejected = app.preprocess_spectra(MLRequest(session_id=self.sid))
        self.assertEqual(rejected.model_dump(), export.return_value)
        export.side_effect = ValueError("Incomplete session")
        with self.assertRaisesRegex(IntersectCapabilityError, "Incomplete session"):
            app.preprocess_spectra(MLRequest(session_id=self.sid))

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
        for model in ("pca_svm", "cnn", "transformer"):
            result = MLResult(**ml.predict(model, self.root, self.sid))
            self.assertEqual(run.call_args.args[0][-1], model)
            self.assertEqual(json.loads(run.call_args.kwargs["input"]), [[1]*2048, [2]*2048])
            self.assertEqual(result.points[0].candidates, ["R6G", "Methylene Blue"])
            self.assertEqual(result.points[1].scores, [])
            self.assertIn("REJECTED (low signal)", result.message)
            self.assertEqual(result.session_id, self.sid)
        self.assertEqual(len(list(self.folder.iterdir())), 4)

    def setup_axis(self, shift):
        profile = dict(method="Lorentzian", reference_cm_1=520.6, peak_cm_1=520.6-shift,
                       previous_offset_cm_1=0., offset_cm_1=shift, snr=30., fwhm_cm_1=8.,
                       excitation_nm=calibration._excitation(shift))
        self.axis = [v+shift for v in calibration._BASE]
        self.save("completion", status="COMPLETED", point_count=2, calibration=profile)
        self.save("dark", integration_ms=100, counts=[10]*2048, shift_cm_1=self.axis, calibration=profile)
        for i in (1, 2):
            self.save(f"point_{i:04d}", phase="point", xy_index=i, shift_offset_cm_1=shift,
                      integration_ms=100, counts=[10+i]*2048, position_mm=dict(X=0,Y=i,Z=2))

    @patch("raman.machine_learning.subprocess.run")
    def test_v2_uses_saved_axis_once_and_its_own_threshold(self, run):
        self.setup_axis(6.213)
        run.return_value.stdout = json.dumps(dict(version="pca_svm_v2.1", threshold=.50,
            rows=[dict(scores=[.40, .50, .49], reason=""), dict(scores=None, reason="ADC saturation")]))
        result = MLResult(**ml.predict("pca_svm_v2", self.root, self.sid))
        data = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(data["shift_cm_1"], self.axis)
        self.assertEqual(data["metadata"][1]["position_mm"]["Y"], 2)
        self.assertEqual(data["points"][0][0], 11)
        self.assertEqual(data["dark"][0], 10)
        self.assertEqual(result.points[0].candidates, ["Methylene Blue"])
        self.assertIn("calibrated axis +6.213", result.message)
        self.assertIn("REJECTED (ADC saturation)", result.message)

    @patch("raman.machine_learning.subprocess.run")
    def test_neural_v2_shares_axis_and_qc_without_publishing_rejected_candidates(self, run):
        self.setup_axis(6.213)
        for name in ("cnn_v2", "transformer_v2"):
            run.return_value.stdout = json.dumps(dict(version=name + ".1", threshold=.50, rows=[
                dict(scores=[.40, .50, .49], reason=""),
                dict(scores=None, reason="outside training range", raw_scores=[.99, .01, .1])]))
            result = MLResult(**ml.predict(name, self.root, self.sid))
            self.assertEqual(result.model, name)
            self.assertEqual(Path(run.call_args.args[0][-2]).name, "ml_neural_v2.py")
            self.assertEqual(run.call_args.args[0][-1], name)
            data = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(data["shift_cm_1"], self.axis)
            self.assertEqual((data["points"][0][0], data["dark"][0]), (11, 10))
            self.assertEqual(result.points[0].candidates, ["Methylene Blue"])
            self.assertEqual(result.points[1].candidates, [])
            self.assertEqual(result.points[1].scores, [])
            self.assertIn("1/2 accepted | 1 rejected", result.message)
            self.assertIn("REJECTED (outside training range) | audit only", result.message)

    @patch("raman.machine_learning.subprocess.run")
    def test_neural_v2_distinguishes_unknown_and_rejected_and_checks_version(self, run):
        self.setup_axis(0.)
        run.return_value.stdout = json.dumps(dict(version="transformer_v2.1", threshold=.50, rows=[
            dict(scores=[.40, .49, .49], reason=""),
            dict(scores=None, reason="ADC saturation", raw_scores=None)]))
        with self.assertRaisesRegex(ValueError, "Incompatible"):
            ml.predict("cnn_v2", self.root, self.sid)
        result = ml.predict("transformer_v2", self.root, self.sid)
        self.assertIn("Point 1: UNKNOWN", result["message"])
        self.assertIn("Point 2: REJECTED (ADC saturation)", result["message"])
        self.assertNotIn("audit only", result["message"])

    @patch("raman.machine_learning.subprocess.run")
    def test_v2_does_not_guess_or_recalibrate(self, run):
        with self.assertRaisesRegex(ValueError, "axis"):
            ml.predict("pca_svm_v2", self.root, self.sid)
        self.setup_axis(6.)
        self.save("point_0002", phase="point", xy_index=2, shift_offset_cm_1=0.,
                  integration_ms=100, counts=[12]*2048)
        with self.assertRaisesRegex(ValueError, "offsets"):
            ml.predict("pca_svm_v2", self.root, self.sid)
        self.setup_axis(6.)
        dark = json.loads((self.folder / "dark.json").read_bytes())
        dark["shift_cm_1"] = [v+6. for v in self.axis]
        self.save("dark", **dark)
        with self.assertRaisesRegex(ValueError, "disagree"):
            ml.predict("pca_svm_v2", self.root, self.sid)
        run.assert_not_called()

    @patch("raman.machine_learning.subprocess.run")
    def test_missing_scores_fail(self, run):
        run.return_value.stdout = "[]"
        with self.assertRaisesRegex(ValueError, "result count"):
            ml.predict("transformer", self.root, self.sid)

    @patch("raman.machine_learning.subprocess.run")
    def test_baseline_controls_are_independent(self, run):
        self.setup_axis(6.213)
        run.return_value.stdout = json.dumps(dict(version="literature_v1", threshold=.50, rows=[
            dict(scores=[.49, .50, .03], reason=""), dict(scores=None, reason="low signal")]))
        app = MachineLearning(SimpleNamespace(data=self.root))
        for name in BASELINES:
            result = getattr(app, name)(MLRequest(session_id=self.sid))
            self.assertEqual(run.call_args.args[0][-1], name)
            self.assertEqual(result.model, name)
            self.assertEqual(result.points[0].candidates, ["Methylene Blue"])
            self.assertEqual(result.points[1].reason, "low signal")

    @patch("raman.machine_learning.subprocess.run")
    def test_compare_four_models_in_one_call_and_preserve_rejections(self, run):
        self.setup_axis(6.213)
        preds = {k: [.6, .2, .9] for k in (*BASELINES, "pca_svm_v2")}
        run.return_value.stdout = json.dumps(dict(version="literature_v1", threshold=.5, rows=[
            dict(scores=preds, reason=""), dict(scores=preds, reason="outside support")]))
        app = MachineLearning(SimpleNamespace(data=self.root))
        result = app.baseline_compare(MLRequest(session_id=self.sid))
        run.assert_called_once()
        self.assertEqual(result.rejected, 1)
        self.assertIn("RamanFormer  1 / 0 / 1", result.message)
        with (self.root.parent / result.report_file).open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["point"] for r in rows], ["1"]*4 + ["2"]*4)
        self.assertEqual({r["prediction"] for r in rows[4:]}, {"REJECTED"})
        self.assertEqual({r["prediction"] for r in rows[:4]}, {"R6G+Ade"})
        self.assertEqual(len(list(self.folder.iterdir())), 4)

    @patch("raman.machine_learning.subprocess.run")
    def test_no_empty_id_or_partial_comparison(self, run):
        with self.assertRaises(ValueError):
            ml.compare(self.root, "")
        run.assert_not_called()
        self.setup_axis(6.213)
        run.return_value.stdout = json.dumps(dict(version="literature_v1", threshold=.50,
            rows=[dict(scores={"baseline_cnn":[.5, .7, .1]}, reason="")]*2))
        with self.assertRaisesRegex(ValueError, "comparison row"):
            ml.compare(self.root, self.sid)
        self.assertFalse((self.root.parent / "Machine_Learning").exists())

    def test_fixed_integration_grid_and_incomplete_focus(self):
        self.save("dark", counts=[10]*2048)
        for i in (1, 2):
            self.save(f"point_{i:04d}", phase="point", xy_index=i, counts=[10+i]*2048)
        self.assertEqual(ml.read_frames(self.root, self.sid), [[1]*2048, [2]*2048])
        self.save("completion", status="COMPLETED", point_count=2, zero_search={})
        with self.assertRaises(ValueError):
            ml.read_frames(self.root, self.sid)
