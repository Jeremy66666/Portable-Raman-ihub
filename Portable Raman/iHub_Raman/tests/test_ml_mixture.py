import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from tempfile import TemporaryDirectory
from make_ml_workflow import document, TITLE, ANALYSIS_TITLE
from raman import ml_pure as pure
from raman.ihub import DataRequest, MachineLearning, schema
from raman.ml_flow import Workflow, define_inputs
from raman.ml_scan_report import MIX_SCANS, VERSION, merge, ScanReport


class TestMixed(unittest.TestCase):
    def test_workflows(self):
        spec = schema(MachineLearning)["capabilities"]["Machine_Learning"]
        meta = dict(name="Machine_Learning", broker_id=2, endpoints_schema=spec)
        self.assertTrue(TITLE.startswith("04 "))
        self.assertTrue(ANALYSIS_TITLE.startswith("05 "))
        group, = document(2, meta, analysis=True)["task_groups"]
        tasks = group["tasks"]
        self.assertEqual(tasks[0]["manual_input_values"], {"session_id": "@mix5"})
        self.assertNotIn("train_models", [t["operation_id"] for t in tasks])
        self.assertEqual(len(tasks), 9)
        for i, j in ((0,1), (1,2), (2,3), (0,5), (5,6), (6,7)):
            edge, = [e for e in group["ui_edges"] if e["target"] == tasks[j]["id"]
                     and e["source"] == tasks[i]["id"]]
            self.assertEqual(edge["data"]["data_mapping"],
                             [dict(source_parameter="data_id", target_parameter="data_id")])

    def test_selection(self):
        with TemporaryDirectory() as t:
            root = Path(t) / "sessions"
            req = DataRequest(session_id="@mix5")
            for name in MIX_SCANS:
                (root.parent / "Test_Data" / "R6G_MB" / name).mkdir(parents=True)
            self.assertEqual(define_inputs(root, req), tuple((s,"") for s in MIX_SCANS))
            self.assertEqual(len(pure.TRAINING_GRIDS), 15)
            run = Workflow(root, Mock())
            with self.assertRaises(ValueError):
                run.train(run.inputs(req)["data_id"], "Retrain")
            run.training.run_all.assert_not_called()
            with self.assertRaises(ValueError):
                define_inputs(root, DataRequest(session_id="@mix5", truth="MB"))
            (root / MIX_SCANS[0]).mkdir(parents=True)
            with self.assertRaises(ValueError):
                define_inputs(root, req)

    def test_point_policy(self):
        rows = [dict(cnn="R6G", screening="PASS", pca_svm_screened="R6G",
                     cnn_screened="R6G", transformer_screened="R6G"),
                dict(cnn="", screening="ADC saturation")]
        call = dict(reason="", both=True, window_both=False, window_R6G=1., window_MB=2.,
                    shape_R6G=1., shape_MB=2.)
        reply = dict(version=VERSION, rows=[call, dict(reason="ADC saturation")])
        merge(rows, reply)
        for m in pure.MODELS:
            self.assertEqual(rows[0][m+"_result"], "R6G+MB")
            self.assertEqual(rows[1][m+"_result"], "EXCLUDED")
        self.assertEqual(rows[0]["cnn"], "R6G")
        call["shape_MB"] = float("nan")
        with self.assertRaises(ValueError):
            merge(rows, reply)

    def test_shared_screen(self):
        def compute(instance):
            instance.models = dict.fromkeys(pure.MODELS, "raw")
            instance.filename, instance.header = "csv", "shared"
        for first in pure.MODELS:
            run = Workflow(None, Mock())
            data = run._remember("x", (("test", ""),))
            with patch.object(ScanReport, "_compute", autospec=True, side_effect=compute) as screen:
                for key in (first, *pure.MODELS):
                    data = run.evaluate(data["data_id"], "analysis_" + key)
                self.assertEqual(screen.call_count, 1)
                self.assertEqual(data["message"].count("shared"), 1)
                run.training.run_all.assert_not_called()
        batch = ScanReport(None, ())
        batch.check([1,2])
        with self.assertRaises(ValueError):
            batch.check([1,3])

