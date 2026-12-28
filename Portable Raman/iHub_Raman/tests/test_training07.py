"""Campaign 07 graph, worker isolation and explicit opt-in. Never start training in tests."""
import io
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from intersect_sdk import IntersectCapabilityError
from pydantic import ValidationError

from make_training_campaign import document
from raman.capabilities import TRAINING_STEPS
from raman.ihub import MachineLearning, TrainingRequest, TrainingLink, schema
from raman.ml_training import TrainingRun


class PipelineTests(unittest.TestCase):
    def test_graph(self):
        spec = schema(MachineLearning)["capabilities"]["Machine_Learning"]
        spec["x-raman-folders"] = {"database": ["private"]}
        metadata = dict(name="Machine_Learning", broker_id=2, endpoints_schema=spec)
        group, = document("2", metadata)["task_groups"]
        self.assertIn("x-raman-folders", spec)
        tasks, edges = group["tasks"], group["ui_edges"]
        self.assertEqual(tuple(t["operation_id"] for t in tasks), (*TRAINING_STEPS, "text-renderer"))
        self.assertEqual(len(edges), len(tasks)-1)
        self.assertEqual(tasks[0]["manual_input_values"], {"mode": "Review"})
        self.assertEqual(len({t["ui_position"]["y"] for t in tasks}), 1)
        for source, target, edge in zip(tasks[:-1], tasks[1:], edges, strict=True):
            self.assertNotIn("x-raman-folders", source["capability_metadata"]["endpoints_schema"])
            self.assertEqual((edge["source"], edge["target"]), (source["id"], target["id"]))
            self.assertEqual(target["task_dependencies"], [source["id"]])
            self.assertGreater(target["ui_position"]["x"], source["ui_position"]["x"])
            src, dest = ("message", "text") if target is tasks[-1] else ("training_id", "training_id")
            self.assertEqual(edge["data"]["data_mapping"], [{"source_parameter":src, "target_parameter":dest}])
        del spec["endpoints"]["fit_cnn"]
        with self.assertRaises(ValueError):
            document("2", metadata)

    def test_inputs(self):
        self.assertEqual(TrainingRequest.model_validate(None).mode, "Review")
        self.assertEqual(TrainingRequest().mode, "Review")
        self.assertEqual(TrainingRequest(mode="Retrain").mode, "Retrain")
        for data in (dict(mode="train"), dict(mode=""), dict(mode="Retrain", out="models")):
            with self.assertRaises(ValidationError):
                TrainingRequest(**data)
        with self.assertRaises(ValidationError):
            TrainingLink(training_id="../models")

    def test_standalone_cannot_fit(self):
        app = MachineLearning(SimpleNamespace(data=None))
        for op in TRAINING_STEPS[1:]:
            with self.assertRaises(IntersectCapabilityError):
                getattr(app, op)(TrainingLink(training_id="a"*32))

    @patch("raman.ml_training.subprocess.Popen")
    def test_unique_step_tokens_and_modes(self, start):
        for mode in ("Review", "Retrain"):
            run = TrainingRun()
            p = start.return_value
            p.stdin = io.BytesIO()
            p.stdout = io.BytesIO(b"".join(
                ('{"step":"%s","message":"ok"}\n' % key).encode() for key in TRAINING_STEPS))
            current = run.advance(TRAINING_STEPS[0], mode=mode)
            self.assertEqual(start.call_args.args[0][-1], mode)
            token = current["training_id"]
            with self.assertRaises(ValueError):
                run.advance("training_data", mode="Retrain")
            with self.assertRaises(ValueError):
                run.advance("refit_all", training_id=token)
            for op in TRAINING_STEPS[1:]:
                with self.assertRaises(ValueError):
                    run.advance(op, training_id="wrong")
                current = run.advance(op, training_id=token)
                self.assertNotEqual(token, current["training_id"])
                token = current["training_id"]
            self.assertIsNone(run.process)
            self.assertIsNone(run.timer)
            self.assertTrue(p.stdin.closed)

    @patch("raman.ml_training.subprocess.Popen")
    def test_abort_on_error(self, start):
        run = TrainingRun()
        p = start.return_value
        p.stdin, p.stdout = io.BytesIO(), io.BytesIO(b'{"error":"Missing grid"}\n')
        with self.assertRaisesRegex(ValueError, "Missing grid"):
            run.advance("training_data", mode="Review")
        self.assertIsNone(run.process)
        self.assertTrue(p.stdin.closed)
