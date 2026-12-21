import json
import tempfile
import unittest
from pathlib import Path
from uuid import UUID

import bind_campaigns as campaigns


def seed():
    endpoints = {name: {"publish": {"message": {"payload": {"$ref": "#/components/schemas/Reply"}}},
                        "description": name} for name in campaigns.OPERATIONS}
    endpoints["start_scan"]["subscribe"] = {
        "message": {"payload": {"properties": {"run_code": {"type": "string"}}}}}
    metadata = {"name": "Portable_Raman", "service_id": 35, "broker_id": 42,
                "endpoints_schema": {"endpoints": endpoints}}
    node = {"capability": "Portable_Raman", "operation_id": "get_status",
            "capability_metadata": metadata}
    return {"id": "original", "selected_broker_id": "42", "task_groups": [{"tasks": [node]}]}


class BindingTests(unittest.TestCase):
    def test_four_independent_documents(self):
        broker, metadata = campaigns.site_binding(seed())
        ids = set()
        docs = campaigns.documents(broker, metadata)
        self.assertEqual(len(docs), 4)
        operations = set()
        for doc in docs:
            self.assertEqual(doc["selected_broker_id"], "42")
            group, = doc["task_groups"]
            action, renderer = group["tasks"]
            edge, = group["ui_edges"]
            op = action["operation_id"]
            operations.add(op)
            for raw in [doc["id"], doc["run_id"], group["id"], action["id"], renderer["id"], edge["id"]]:
                self.assertEqual(UUID(raw).version, 4)
                self.assertNotIn(raw, ids)
                ids.add(raw)
            self.assertEqual(action["capability_metadata"], metadata)
            self.assertEqual(action["endpoint_channel"], metadata["endpoints_schema"]["endpoints"][op])
            if op == "start_scan":
                self.assertEqual(action["manual_input_values"], {"run_code": ""})
            else:
                self.assertNotIn("manual_input_values", action)
            self.assertEqual(renderer["task_dependencies"], [action["id"]])
            inputs = renderer["manual_input_values"]["__visualization_config"]["input_mappings"]
            self.assertEqual(inputs["text"], {"sourceNodeId": action["id"], "sourcePath": "message"})
            self.assertEqual((edge["source"], edge["target"]), (action["id"], renderer["id"]))
            self.assertEqual(edge["data"]["data_mapping"],
                             [{"source_parameter": "message", "target_parameter": "text"}])
        self.assertEqual(operations, {"get_status", "simulate", "start_scan", "stop_scan"})
        docs[0]["task_groups"][0]["tasks"][0]["capability_metadata"]["service_id"] = 99
        self.assertEqual(metadata["service_id"], 35)
        self.assertEqual(docs[1]["task_groups"][0]["tasks"][0]["capability_metadata"]["service_id"], 35)

    def test_seed_inputs_are_not_copied(self):
        doc = seed()
        node = doc["task_groups"][0]["tasks"][0]
        node.update(operation_id="start_scan", manual_input_values={"run_code": "previous-run"})
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "Exported parameters 100 \u00b5m.icmp"
            original.write_text(json.dumps(doc), encoding="utf-8-sig")
            before = original.read_bytes()
            output = campaigns.bind(original)
            self.assertNotEqual(output, campaigns.bind(original))
            self.assertEqual(original.read_bytes(), before)
            paths = list(output.glob("*.icmp"))
            self.assertEqual(len(paths), 4)
            for path in paths:
                data = path.read_text(encoding="utf-8")
                self.assertNotIn("previous-run", data)
                self.assertNotEqual(json.loads(data)["id"], doc["id"])

    def test_ambiguous_or_invalid_service(self):
        doc = seed()
        doc["task_groups"] *= 2
        with self.assertRaises(ValueError):
            campaigns.site_binding(doc)
        for bad in (None, {}, {"task_groups": []}, {"task_groups": [None]}):
            with self.assertRaises(ValueError):
                campaigns.site_binding(bad)
        broker, metadata = campaigns.site_binding(seed())
        for replacement in ({"broker_id": 9}, {"service_id": True},
                            {"name": "EBL_Auto_Transfer"}, {"endpoints_schema": {}}):
            with self.assertRaises(ValueError):
                campaigns.documents(broker, dict(metadata, **replacement))
        with self.assertRaises(ValueError):
            campaigns.documents("", metadata)
        del metadata["endpoints_schema"]["endpoints"]["stop_scan"]
        with self.assertRaisesRegex(ValueError, "stop_scan"):
            campaigns.documents(broker, metadata)


if __name__ == "__main__":
    unittest.main()
