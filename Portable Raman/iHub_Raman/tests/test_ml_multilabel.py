from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock

from make_multilabel import campaign
from raman.ihub import DataRequest, MachineLearning, schema
from raman.ml_flow import Workflow
from raman.ml_multilabel_report import summary,convert,VERSION,CATEGORIES,MultiReport
from raman.ml_pure import MODELS
from raman.ml_scan_report import MIX_SCANS


class MultiLabelTests(unittest.TestCase):
    def test_campaign(self):
        cap=schema(MachineLearning)["capabilities"]["Machine_Learning"]
        doc=campaign(dict(name="Machine_Learning",broker_id=2,endpoints_schema=cap))
        group,=doc["task_groups"]
        source,*nodes=group["tasks"]
        self.assertEqual(source["manual_input_values"],dict(session_id=MIX_SCANS[2],analysis_mode="Multi-label"))
        self.assertEqual(DataRequest().analysis_mode,"Standard")
        self.assertEqual(len(nodes),6)
        self.assertEqual(len(group["ui_edges"]),6)
        for name,task,view in zip(MODELS,nodes[:3],nodes[3:],strict=True):
            self.assertEqual(task["operation_id"],"analysis_"+name)
            self.assertEqual(view["operation_id"],"text-renderer")
            self.assertEqual(view["task_dependencies"],[task["id"]])
            self.assertEqual(view["manual_input_values"]["__visualization_config"]["input_mappings"]["text"]["sourceNodeId"],task["id"])
            self.assertTrue(any(e["source"]==task["id"] and e["target"]==view["id"] for e in group["ui_edges"]))

    def test_summary(self):
        rows=[dict(cnn_result=label) for label in CATEGORIES]
        for line in ("Total spectra 5","R6G detected 2/5","MB detected 2/5","R6G + MB 1","DI Water 1","Unknown 1"):
            self.assertIn(line," ".join(summary(rows,"cnn").split()))

    def test_no_shared_override(self):
        raw=[
            dict(r6g=1.,mb=-1.,result="R6G only",reason=""),
            dict(r6g=1.,mb=1.,result="R6G + MB",reason=""),
            dict(r6g=-1.,mb=2.,result="MB only",reason="")]
        item=dict(excluded="",calls=dict(zip(MODELS,raw)))
        p=dict(version=VERSION,rows=[item])
        row,=convert(p,[dict(point=1)])
        self.assertEqual([row[name+"_result"] for name in MODELS],["R6G only","R6G + MB","MB only"])
        raw[0]["mb"]=2.
        with self.assertRaises(ValueError):
            convert(p,[dict(point=1)])

    def test_handles(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)/"sessions"
            (root/MIX_SCANS[2]).mkdir(parents=True)
            f=Workflow(root,Mock())
            req=DataRequest(analysis_mode="Multi-label",session_id=MIX_SCANS[2])
            with self.assertRaises(ValueError):
                f.inputs(DataRequest(analysis_mode="Multi-label"))
            source=f.inputs(req)
            with self.assertRaises(ValueError):
                f.train(source["data_id"],"Retrain")
            f.training.run_all.assert_not_called()
            with patch.object(MultiReport,"_compute",autospec=True) as mock:
                def fake(report):
                    report.models={name:"result " + name for name in MODELS}
                    report.filename="test.csv"
                mock.side_effect=fake
                for key in MODELS:
                    source=f.evaluate(source["data_id"],"analysis_"+key)
                    self.assertEqual(source["message"],"result "+key+"\ntest.csv")
                self.assertEqual(mock.call_count,1)

