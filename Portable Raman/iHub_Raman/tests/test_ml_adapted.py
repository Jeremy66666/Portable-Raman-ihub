"""Offline checks for the two independent multi-label branches of Campaign 05."""
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from make_ml_workflow import document
from raman import ml_pure as pure
from raman.ihub import DataRequest, MachineLearning, schema
from raman.ml_flow import Workflow
from raman.ml_multilabel_report import (
    ADAPTED_MODELS, ADAPTED_VERSION, MultiReport, VERSION, convert,
)
from raman.ml_scan_report import MIX_SCANS, ScanReport


def reply(version, models):
    calls = [
        dict(r6g=1., mb=-1., result="R6G only", reason=""),
        dict(r6g=1., mb=2., result="R6G + MB", reason=""),
        dict(r6g=0., mb=1., result="MB only", reason=""),
    ]
    invalid = dict(r6g=None, mb=None, result="Unknown", reason="ADC saturation")
    return dict(version=version, rows=[
        dict(excluded="", calls=dict(zip(models, calls, strict=True))),
        dict(excluded="ADC saturation", calls=dict.fromkeys(models, invalid)),
    ])


class AdaptedTests(unittest.TestCase):
    def test_campaign_labels(self):
        service = schema(MachineLearning)
        spec = dict(service["capabilities"]["Machine_Learning"], components=service["components"])
        meta = dict(name="Machine_Learning", broker_id=2, endpoints_schema=spec)
        doc = document(2, meta, analysis=True, multilabel=True)
        tasks = doc["task_groups"][0]["tasks"]
        self.assertIn("adapted multi-label", doc["description"])
        self.assertEqual(tasks[0]["manual_input_values"],
                         dict(session_id=MIX_SCANS[2], analysis_mode="Multi-label"))
        self.assertEqual(tasks[-1]["manual_input_values"]["__visualization_name"],
                         "Adapted baselines | Multi-label")

    def test_independent_predictions_and_single_export(self):
        run = Workflow(Path("sessions"), Mock())
        frames = dict(calibrated=True, shift_cm_1=[330,332], points=[[1,2],[65535,2]], dark=[0,0],
                      metadata=[dict(power="HIGH", integration_ms=300, xy_index=i) for i in (1,2)])
        with patch("raman.ml_flow.define_inputs", return_value=(("scan","R6G"),)):
            data = run.inputs(DataRequest(session_id=MIX_SCANS[2], analysis_mode="Multi-label"))
        v3 = reply(VERSION, pure.MODELS)
        adapted = reply(ADAPTED_VERSION, ADAPTED_MODELS)
        with (patch.object(pure, "select", return_value=Path("Test_Data/R6G/scan")),
              patch.object(pure.ml, "read_frames", return_value=frames),
              patch.object(pure.ml, "_run_worker", side_effect=[v3, adapted]) as worker,
              patch.object(MultiReport, "save", side_effect=["analysis.csv", "baselines.csv"]) as save):
            first = run.evaluate(data["data_id"], "analysis_pca_svm")
            self.assertIn("Multi-label V3.0", first["message"])
            for op in ("baseline_svm", "baseline_deepcnn", "baseline_transformer"):
                data = run.evaluate(data["data_id"], op)
        self.assertEqual(worker.call_count, 2)
        old, new = worker.call_args_list
        self.assertEqual((old.args[0], new.args[0]), (VERSION, ADAPTED_VERSION))
        self.assertEqual(new.args[2].name, "ml_adapted_worker.py")
        self.assertEqual(old.args[1], new.args[1])
        self.assertEqual(set(new.args[1][0]), {"points", "dark", "shift_cm_1"})
        self.assertEqual([c.args[0] for c in save.call_args_list], ["_multilabel", "_adapted_multilabel"])
        valid, invalid = save.call_args_list[1].args[1]
        self.assertEqual((valid["session"], valid["point"], valid["version"]), ("scan",1,ADAPTED_VERSION))
        self.assertEqual([valid[k+"_result"] for k in ADAPTED_MODELS], ["R6G only","R6G + MB","MB only"])
        self.assertEqual((valid["pca_svm_MB_margin"],valid["deepcnn_MB_logit"]), (-1.,2.))
        self.assertEqual((valid["ramanformer_R6G_detected"], valid["ramanformer_MB_detected"]), (0,1))
        self.assertEqual(invalid["deepcnn_reason"], "ADC saturation")
        msg = data["message"]
        for text in ("PCA-SVM", "DeepCNN", "RamanFormer", "R6G + MB 1/2", "baselines.csv"):
            self.assertEqual(msg.count(text), 1)
        self.assertEqual(msg.count("Unknown 1"), 3)
        self.assertNotIn("Single-label", msg)
        run.training.run_all.assert_not_called()

    def test_mismatched_reply(self):
        def check(payload):
            return convert(payload, [{},{}], version=ADAPTED_VERSION, models=ADAPTED_MODELS)

        with self.assertRaises(ValueError):
            check(reply(VERSION, pure.MODELS))
        with self.assertRaises(ValueError):
            check(reply(ADAPTED_VERSION, pure.MODELS))
        for score in (float("nan"), -1.):
            result = reply(ADAPTED_VERSION, ADAPTED_MODELS)
            result["rows"][0]["calls"]["deepcnn"]["mb"] = score
            with self.assertRaises(ValueError):
                check(result)

    def test_standard_is_unchanged(self):
        run = Workflow(None, Mock())
        token = run._remember("scan", (("scan",""),))
        with patch.object(ScanReport, "baseline", return_value="Original vote") as single:
            result = run.evaluate(token["data_id"], "baseline_svm")
        single.assert_called_once()
        self.assertIn("Pure baselines", result["message"])
        self.assertIn("Original vote", result["message"])
