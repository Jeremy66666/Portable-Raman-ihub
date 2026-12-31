"""Check the saved comparison workflow without starting iHub or any instrument."""
import unittest

from make_ml_workflow import ANALYSIS_TITLE, document
from raman.ihub import DataRequest, MachineLearning, schema
from raman.ml_scan_report import MIX_SCANS


class CombinedAnalysisTests(unittest.TestCase):
    def setUp(self):
        service = schema(MachineLearning)
        spec = dict(service["capabilities"]["Machine_Learning"], components=service["components"])
        self.meta = dict(name="Machine_Learning", broker_id=2, endpoints_schema=spec)

    def test_two_lanes_and_four_panels(self):
        doc = document(2, self.meta, analysis=True, multilabel=True)
        self.assertEqual(doc["name"], ANALYSIS_TITLE)
        group, = doc["task_groups"]
        tasks, edges = group["tasks"], group["ui_edges"]
        by_id = {task["id"]: task["operation_id"] for task in tasks}
        self.assertEqual(len(by_id), 11)
        ops = [t["operation_id"] for t in tasks if t["hierarchy"] == "capability"]
        self.assertEqual(ops, ["input_data", "analysis_pca_svm", "analysis_cnn",
                               "analysis_transformer", "baseline_svm", "baseline_deepcnn",
                               "baseline_transformer"])
        req = DataRequest(**tasks[0]["manual_input_values"])
        self.assertEqual((req.session_id, req.analysis_mode), (MIX_SCANS[2], "Multi-label"))
        self.assertEqual(len({e["id"] for e in edges}), 11)
        self.assertEqual(len(edges), 11)
        panels = []
        links = []
        order = []
        for t in tasks:
            incoming = [edge for edge in edges if edge["target"] == t["id"]]
            self.assertCountEqual(t["task_dependencies"], [e["source"] for e in incoming])
            if t["operation_id"] == "text-renderer":
                edge, = incoming
                cfg = t["manual_input_values"]["__visualization_config"]
                self.assertEqual(cfg["input_mappings"]["text"],
                                 dict(sourceNodeId=edge["source"], sourcePath="message"))
                self.assertEqual(edge["data"]["data_mapping"],
                                 [dict(source_parameter="message", target_parameter="text")])
                panels.append(by_id[edge["source"]])
                continue
            self.assertEqual(t["capability"], "Machine_Learning")
            for edge in incoming:
                pair = by_id[edge["source"]], t["operation_id"]
                if edge["data"].get("isDependencyEdge"):
                    self.assertEqual(edge["data"]["data_mapping"], [])
                    order.append(pair)
                else:
                    self.assertEqual(edge["data"]["data_mapping"],
                                     [dict(source_parameter="data_id", target_parameter="data_id")])
                    links.append(pair)
        self.assertEqual(panels, [*ops[1:4], ops[-1]])
        self.assertEqual(order, [(ops[3], ops[4])])
        self.assertCountEqual(links, [(ops[i], ops[j]) for i, j in
                                      ((0, 1), (1, 2), (2, 3), (0, 4), (4, 5), (5, 6))])

    def test_require_mode_in_broker_schema(self):
        self.meta["endpoints_schema"].pop("components")
        with self.assertRaisesRegex(ValueError, "multi-label"):
            document(2, self.meta, analysis=True, multilabel=True)
