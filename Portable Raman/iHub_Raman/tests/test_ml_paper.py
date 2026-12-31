"""The 06 default has one fixed mixed grid and no route to training."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from raman.ihub import DataRequest, MachineLearning, schema
from raman.ml_flow import Workflow
from raman.ml_paper_report import GRID, PaperReport, trial_rows
from raman.ml_pure import LABELS
from make_paper_trial import paper_campaign


class TrialTests(unittest.TestCase):
    def test_graph(self):
        meta = dict(name="Machine_Learning",broker_id=2,
                    endpoints_schema=schema(MachineLearning)["capabilities"]["Machine_Learning"])
        doc = paper_campaign(meta)
        group, = doc["task_groups"]
        nodes = group["tasks"]
        self.assertEqual(nodes[0]["manual_input_values"], {"session_id":"@paper03"})
        self.assertEqual(len(group["ui_edges"]),9)
        self.assertFalse(any(t["operation_id"]=="train_models" for t in nodes))
        self.assertEqual([n["operation_id"] for n in nodes].count("text-renderer"),2)

    def test_guard(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "sessions"
            (root.parent/"Test_Data"/"R6G_MB"/GRID).mkdir(parents=True)
            wf = Workflow(root, Mock())
            out = wf.inputs(DataRequest(session_id="@paper03"))
            pairs, _, _, scans = wf._lookup(out["data_id"])
            self.assertEqual(pairs, ((GRID,""),))
            self.assertIsInstance(scans,PaperReport)
            with self.assertRaises(ValueError):
                wf.train(out["data_id"],"Retrain")
            wf.training.run_all.assert_not_called()
            for extra in (dict(truth="R6G"),dict(session_id_2=GRID),dict(truth_3="MB")):
                with self.assertRaises(ValueError):
                    wf.inputs(DataRequest(session_id="@paper03",**extra))
            with self.assertRaises(ValueError):
                scans.check([dict(points=[1]*99)])
            scans.check([dict(points=[1]*100)])
            with self.assertRaises(ValueError):
                scans.check([dict(points=[2]*100)])

    def test_trials(self):
        controls = [dict(session=GRID,point=i,screening="PASS",source="Test_Data",deepcnn="R6G")
                    for i in range(1,101)]
        controls[-1].update(deepcnn="",screening="ADC saturation")
        out = dict(version="liu-raw-2017-run1", labels=LABELS,
                   rows=[dict(label="R6G",scores=[.8,.1,.1],reason="") for _ in range(99)]
                        + [dict(label="", scores=[],reason="ADC saturation")])
        with patch("raman.ml_paper_report.pure.ml._run_worker",return_value=out):
            rows = trial_rows([],controls)
            self.assertEqual(rows[-1]["liu_raw"],"")
            self.assertEqual(len(rows),100)
            out["rows"][0]["scores"]=[.1,.7,.2]
            with self.assertRaises(ValueError):
                trial_rows([],controls)

