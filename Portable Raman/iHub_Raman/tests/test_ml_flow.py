"""Tests for the two model lanes, the shared selection and the read-only default."""
import json
import unittest
from unittest.mock import Mock, patch
from pydantic import ValidationError
from make_ml_workflow import document
from raman.capabilities import WORKFLOW
from raman.ihub import DataLink, DataRequest, MachineLearning, TrainModelsRequest, schema
from raman.ml_flow import Workflow
from raman.ml_advanced import DEFAULTS, parse_settings


class CompactTests(unittest.TestCase):
    def test_graph(self):
        spec = schema(MachineLearning)["capabilities"]["Machine_Learning"]
        spec["x-raman-folders"] = {"sessions": ["private"]}
        group, = document(2, dict(name="Machine_Learning", broker_id=2, endpoints_schema=spec))["task_groups"]
        tasks, edges = group["tasks"], group["ui_edges"]
        self.assertEqual(tuple(n["operation_id"] for n in tasks if n["hierarchy"]=="capability"), WORKFLOW)
        self.assertEqual(len(edges), 10)
        order, = [e for e in edges if e["data"].get("isDependencyEdge")]
        self.assertEqual((order["source"], order["target"]), (tasks[4]["id"],tasks[6]["id"]))
        self.assertEqual(order["data"]["data_mapping"], [])
        self.assertEqual(len(tasks), 10)
        self.assertEqual(tasks[1]["manual_input_values"], {"mode":"Review"})
        self.assertIn("x-raman-folders", spec)
        for node in tasks:
            if "capability_metadata" in node:
                self.assertNotIn("x-raman-folders", node["capability_metadata"]["endpoints_schema"])
        for i, j in ((0,1),(1,2),(2,3),(3,4),(4,5),(1,6),(6,7),(7,8),(8,9)):
            src, dst = tasks[i], tasks[j]
            edge, = [e for e in edges if e["target"]==dst["id"] and e["data"]["data_mapping"]]
            self.assertEqual(edge["source"], src["id"])
            self.assertEqual(dst["task_dependencies"], [src["id"]] + ([tasks[4]["id"]] if j==6 else []))
            p,q = ("message","text") if j in (5,9) else ("data_id","data_id")
            self.assertEqual(edge["data"]["data_mapping"],[dict(source_parameter=p,target_parameter=q)])
            if j in (5,9):
                config = dst["manual_input_values"]["__visualization_config"]
                self.assertEqual(config["input_mappings"]["text"]["sourceNodeId"],src["id"])

    def test_inputs(self):
        self.assertEqual(TrainModelsRequest(data_id="b"*32).mode, "Review")
        self.assertFalse(DataRequest.model_validate(None).session_id)
        with self.assertRaises(ValidationError):
            DataLink(data_id="../models")
        with self.assertRaises(ValidationError):
            TrainModelsRequest(data_id="a"*32, mode="Train")
        with self.assertRaises(ValidationError):
            DataRequest(session_id="../Data_Base")

    def test_guards(self):
        run=Workflow(None, Mock())
        pairs=(("trial",""),)
        token=run._remember("file", pairs)["data_id"]
        with self.assertRaises(ValueError):
            run.train(token,"Retrain")
        with self.assertRaises(ValueError):
            run.evaluate("b"*32,"analysis_cnn")
        selected=run.train(token,"Review")
        self.assertEqual(run._lookup(selected["data_id"])[0],pairs)
        run.training.run_all.assert_not_called()

    def test_defaults_and_advanced_settings(self):
        self.assertEqual(TrainModelsRequest(data_id="b"*32).advanced, "")
        self.assertEqual(parse_settings(""), DEFAULTS)
        self.assertEqual(parse_settings(json.dumps(DEFAULTS)), DEFAULTS)
        changes = dict(cnn_batch="32", cnn_lr="0.0006", svm_c="2", gamma="scale")
        cfg = parse_settings(json.dumps(changes))
        self.assertEqual(cfg,dict(DEFAULTS,cnn_batch=32,cnn_lr=.0006,svm_c=2,gamma="scale"))
        for invalid in (dict(cnn_lr=0),dict(cnn_batch=20),dict(transformer_epochs=1.5),
                        dict(seed=True),dict(svm_c="NaN"),dict(seed=-1),dict(pca_components=0),
                        dict(out="models"),dict(kernel="linear", gamma=.001),dict(split="pixels"),
                        dict(water_quantile=.4),dict(dye_similarity=2),dict(cnn_epochs=101)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_settings(json.dumps(invalid))
        for raw in ('{"seed":1,"seed":2}', '[]', 'false', '{', None):
            with self.assertRaises(ValueError):
                parse_settings(raw)

    @patch("raman.ml_flow.controls")
    def test_candidate_and_preview(self, controls):
        controls.return_value = dict(folder="reference")
        run=Workflow(None, Mock())
        selection=run._remember("database",())["data_id"]
        cfg=dict(DEFAULTS, cnn_epochs=1, split="swap")
        raw=json.dumps(cfg)
        for mode,advanced in (("Review", raw), ("Retrain", ""), ("Retrain", raw)):
            run.training.run_all.reset_mock()
            report=dict(mode=mode, folder="experiment",holdout=dict(
                classifiers=dict(cnn=dict(accuracy=.5,macro_f1=.4)),by_class={"x":{"review":2}}))
            if advanced and mode=="Retrain":
                report["config"]=cfg
            run.training.run_all.return_value=("report",report)
            token=run.train(selection,mode,advanced)["data_id"]
            controls.assert_called_with("Review")
            result=run.evaluate(token,"analysis_cnn")["message"]
            if mode=="Retrain" and advanced:
                run.training.run_all.assert_called_once_with(mode,settings=cfg)
                self.assertIn("cnn_epochs=1",result)
                self.assertIn("Different test grids",result)
            else:
                run.training.run_all.assert_called_once_with(mode)
                if mode=="Review":
                    self.assertIn("Preview only",result)
        self.assertEqual(controls.call_count,3)

    @patch("raman.ml_flow.controls")
    def test_lanes_do_not_share_output(self, controls):
        item=dict(accuracy=0.75,macro_f1=0.72)
        controls.return_value=dict(holdout=dict.fromkeys(("pca_svm","deepcnn","ramanformer"),item),folder="baseline")
        run=Workflow(None, Mock())
        run.training.run_all.return_value=("report",dict(mode="Review",holdout=dict(
            classifiers=dict.fromkeys(("pca_svm","cnn","transformer"),item),by_class={"x":{"review":2}})))
        token=run._remember("db",())["data_id"]
        common=run.train(token,"Review")
        controls.assert_called_once_with("Review")
        for lane,a,b in [(WORKFLOW[2:5],"Joint QC","DeepCNN"),(WORKFLOW[5:],"RamanFormer","Joint QC")]:
            last=common
            for op in lane:
                last=run.evaluate(last["data_id"],op)
            self.assertIn(a,last["message"])
            self.assertNotIn(b,last["message"])
            self.assertEqual(last["message"].count("75.00%"),3)
