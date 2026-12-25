import json
import tempfile
import unittest
from pathlib import Path
from uuid import UUID

import bind_campaigns as campaigns


def seed(*extra_raman_operations):
    def node(name, service_id, *methods):
        endpoints = {op: {"publish": {"message": {"payload": {"$ref": "#/components/schemas/Reply"}}},
                          "description": op} for op in methods}
        metadata = {"name": name, "service_id": service_id, "broker_id": 42,
                    "endpoints_schema": {"endpoints": endpoints}}
        return {"capability": name, "operation_id": methods[0], "capability_metadata": metadata}
    tasks = [node("Portable_Raman", 35, "open_controller", "auto_focus", *extra_raman_operations),
             node("Globus_Transfer", 36, "globus_transfer")]
    return {"id": "original", "selected_broker_id": "42", "task_groups": [{"tasks": tasks}]}


class BindingTests(unittest.TestCase):
    def test_calibrated_scan_templates_have_only_direct_dependencies(self):
        doc = seed("calibration", "line_scan", "grid_scan")
        node = doc["task_groups"][0]["tasks"][0]
        node.update(operation_id="line_scan", manual_input_values={"session_id": "previous-run"})
        broker, metadata = campaigns.site_binding(doc)
        docs = campaigns.documents(broker, metadata)
        self.assertEqual([d["name"][:2] for d in docs], ["00", "01", "02", "03", "04", "05"])
        ids = set()
        for scan, document in zip(("line_scan", "grid_scan"), docs[4:]):
            self.assertNotIn("previous-run", json.dumps(document))
            group, = document["task_groups"]
            tasks = group["tasks"]
            self.assertEqual([task["operation_id"] for task in tasks],
                             ["calibration", "auto_focus", scan, "globus_transfer", "text-renderer"])
            self.assertEqual(tasks[0]["task_dependencies"], [])
            self.assertEqual(len(group["ui_edges"]), 4)
            for src, dst, edge in zip(tasks, tasks[1:], group["ui_edges"]):
                self.assertNotIn(src["id"], ids)
                ids.add(src["id"])
                self.assertEqual(dst["task_dependencies"], [src["id"]])
                self.assertEqual((edge["source"], edge["target"]), (src["id"], dst["id"]))
                self.assertLess(src["ui_position"]["x"], dst["ui_position"]["x"])
                owner = "Globus_Transfer" if src["operation_id"] == "globus_transfer" else "Portable_Raman"
                self.assertEqual(src["capability_metadata"], metadata[owner])
                endpoints = metadata[owner]["endpoints_schema"]["endpoints"]
                self.assertEqual(src["endpoint_channel"], endpoints[src["operation_id"]])
                if dst["hierarchy"] == "capability":
                    self.assertTrue(edge["data"]["isDependencyEdge"])
                    self.assertEqual(edge["data"]["data_mapping"], [])
            self.assertEqual(tasks[-2]["manual_input_values"], {"session_id": ""})
            renderer = tasks[-1]["manual_input_values"]["__visualization_config"]
            self.assertEqual(renderer["input_mappings"]["text"],
                             {"sourceNodeId": tasks[-2]["id"], "sourcePath": "message"})

    def test_only_generate_scan_templates_for_available_endpoints(self):
        for extra, numbers in [(("line_scan", "grid_scan"), []), (("calibration",), []),
                               (("calibration", "line_scan"), ["04"]),
                               (("calibration", "grid_scan"), ["05"])]:
            with self.subTest(extra=extra):
                docs = campaigns.documents(*campaigns.site_binding(seed(*extra)))
                self.assertEqual([doc["name"][:2] for doc in docs[4:]], numbers)
        broker, metadata = campaigns.site_binding(seed("calibration", "grid_scan"))
        metadata["Portable_Raman"]["endpoints_schema"]["endpoints"]["grid_scan"] = None
        with self.assertRaisesRegex(ValueError, "grid_scan"):
            campaigns.documents(broker, metadata)

    def test_extra_model_does_not_change_acquisition_templates(self):
        doc = seed()
        doc["task_groups"][0]["tasks"].append({"capability": "Machine_Learning", "operation_id": "cnn"})
        self.assertEqual(campaigns.site_binding(doc), campaigns.site_binding(seed()))

    def test_three_independent_documents(self):
        broker, metadata = campaigns.site_binding(seed())
        ids = set()
        docs = campaigns.documents(broker, metadata)
        self.assertEqual(len(docs), 4)
        operations = set()
        for doc in docs[:3]:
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
            owner = "Globus_Transfer" if op == "globus_transfer" else "Portable_Raman"
            self.assertEqual(action["capability"], owner)
            self.assertEqual(action["capability_metadata"], metadata[owner])
            self.assertEqual(action["endpoint_channel"], metadata[owner]["endpoints_schema"]["endpoints"][op])
            if op == "globus_transfer":
                self.assertEqual(action["manual_input_values"], {"session_id": ""})
            else:
                self.assertNotIn("manual_input_values", action)
            self.assertEqual(renderer["task_dependencies"], [action["id"]])
            inputs = renderer["manual_input_values"]["__visualization_config"]["input_mappings"]
            self.assertEqual(inputs["text"], {"sourceNodeId": action["id"], "sourcePath": "message"})
            self.assertEqual((edge["source"], edge["target"]), (action["id"], renderer["id"]))
            self.assertEqual(edge["data"]["data_mapping"],
                             [{"source_parameter": "message", "target_parameter": "text"}])
        self.assertEqual(operations, {"open_controller", "auto_focus", "globus_transfer"})
        linked, = docs[3]["task_groups"]
        first, second, output = linked["tasks"]
        self.assertEqual((first["operation_id"], second["operation_id"]), ("auto_focus", "globus_transfer"))
        self.assertEqual(second["task_dependencies"], [first["id"]])
        self.assertEqual(second["manual_input_values"], {"session_id": ""})
        self.assertEqual(output["task_dependencies"], [second["id"]])
        self.assertEqual(linked["ui_edges"][0]["source"], first["id"])
        self.assertEqual(linked["ui_edges"][0]["target"], second["id"])
        docs[0]["task_groups"][0]["tasks"][0]["capability_metadata"]["service_id"] = 99
        self.assertEqual(metadata["Portable_Raman"]["service_id"], 35)
        self.assertEqual(docs[1]["task_groups"][0]["tasks"][0]["capability_metadata"]["service_id"], 35)

    def test_seed_inputs_are_not_copied(self):
        doc = seed()
        node = doc["task_groups"][0]["tasks"][0]
        node.update(operation_id="auto_focus", manual_input_values={"old_value": "previous-run"})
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
        for replacement in ({"broker_id": 9}, {"service_id": True}, {"service_id": 35}, {"service_id": 0},
                            {"name": "EBL_Auto_Transfer"}, {"endpoints_schema": {}}):
            invalid = dict(metadata["Globus_Transfer"], **replacement)
            with self.assertRaises(ValueError):
                campaigns.documents(broker, dict(metadata, Globus_Transfer=invalid))
        with self.assertRaises(ValueError):
            campaigns.documents("", metadata)
        endpoints = metadata["Portable_Raman"]["endpoints_schema"]["endpoints"]
        del endpoints["auto_focus"]
        with self.assertRaisesRegex(ValueError, "auto_focus"):
            campaigns.documents(broker, metadata)
        endpoints["globus_transfer"] = {}
        with self.assertRaisesRegex(ValueError, "outdated endpoints"):
            campaigns.documents(broker, metadata)

    def test_requires_both_capabilities_in_same_export(self):
        doc = seed()
        doc["task_groups"][0]["tasks"].pop()
        with self.assertRaisesRegex(ValueError, "Globus_Transfer"):
            campaigns.site_binding(doc)


if __name__ == "__main__":
    unittest.main()
