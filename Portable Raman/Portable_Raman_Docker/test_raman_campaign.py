"""Run inside the v0.1.4 orchestrator image. No broker or instrument required."""
import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

from intersect_orchestrator.app.api.v1.endpoints.orchestrator.models.campaign import (
    Campaign, Input, Output, Task, TaskGroup, Value,
)
from raman_campaign import (
    CALIBRATION, FOCUS, MODELS, SCANS, TRANSFER, RamanOrchestrator, bind_campaign,
)


def node(endpoint, *parents, **manual):
    hierarchy, capability, method = endpoint
    port = None
    if manual:
        port = Input(schema={"type": "object", "properties": {
            k: {"type": "string", "default": v} for k, v in manual.items()}},
            values=[Value(id=uuid4(), var=k) for k in manual])
    return Task(id=uuid4(), hierarchy=hierarchy, capability=capability, operation_id=method,
                task_dependencies=[p.id for p in parents], input=port)


def campaign(*tasks):
    return Campaign(id=uuid4(), run_id=uuid4(), name="Raman", user="test",
                    task_groups=[TaskGroup(id=uuid4(), tasks=list(tasks))])


class DataFlowTests(unittest.TestCase):
    def bind(self, *tasks):
        original = campaign(*tasks)
        before = original.model_dump()
        run = bind_campaign(original)
        self.assertEqual(before, original.model_dump())
        self.runner = RamanOrchestrator(intersect_client=None)
        self.state = SimpleNamespace(campaign=run, resolved_output_values={})
        return run.task_groups[0].tasks

    def result(self, task, **data):
        self.runner._store_task_output_values(self.state, task.id, json.dumps(data).encode())

    def request(self, task):
        data = self.runner._build_task_request_payload(task, self.state.resolved_output_values)
        return json.loads(data or b"null") or {}

    def test_calibration_and_scan_upload_exact_result_in_reverse_editor_order(self):
        for endpoint in SCANS:
            with self.subTest(endpoint=endpoint):
                cal = node(CALIBRATION)
                af = node(FOCUS, cal, calibration_id="")
                scan = node(endpoint, af, session_id="")
                upload = node(TRANSFER, scan, session_id="")
                message = Value(id=uuid4(), var="message")
                upload.output = Output(schema={"type": "object"}, values=[message])
                models = [node(m, scan) for m in MODELS]
                after = node(next(iter(MODELS)), upload)
                after, *models, upload, scan, af, cal = self.bind(after, *models, upload, scan, af, cal)
                self.assertIn(message, upload.output.values)
                self.result(cal, calibration_id="current-calibration")
                self.assertEqual(self.request(af), {"calibration_id": "current-calibration"})
                self.result(af, session_id="focus-session")
                link = self.request(scan)["focus_id"]
                self.assertRegex(link, r"^[a-f0-9]{32}$")
                self.assertEqual(self.request(scan)["session_id"], "focus-session")
                self.assertNotIn("session_id", self.request(upload))
                self.result(scan, session_id="scan-session")
                self.assertEqual(self.request(upload), {"session_id": "scan-session", "focus_id": link})
                for model in models:
                    self.assertEqual(self.request(model), {"session_id": "scan-session"})
                self.result(upload, session_id="scan-session", message="verified")
                self.assertEqual(self.request(after), {"session_id": "scan-session"})
                self.assertEqual(self.state.resolved_output_values[message.id], "verified")

    def test_one_focus_silicon_calibration_then_scan_and_transfer(self):
        for endpoint in SCANS:
            for reverse in (True, False):
                with self.subTest(endpoint=endpoint, reverse=reverse):
                    af = node(FOCUS)
                    # Old nodes had no port. A new port contains a blank ID.
                    cal = node(CALIBRATION, af, session_id="") if reverse else node(CALIBRATION, af)
                    message = Value(id=uuid4(), var="message")
                    cal.output = Output(schema={"type":"object"}, values=[message])
                    scan = node(endpoint, cal, session_id="", calibration_id="")
                    upload = node(TRANSFER, scan)
                    order = (af, cal, scan, upload)
                    bound = self.bind(*(order[::-1] if reverse else order))
                    af, cal, scan, upload = bound[::-1] if reverse else bound
                    self.assertEqual(self.request(af), {})
                    self.assertNotIn("session_id", self.request(cal))
                    self.result(af, session_id="focus-session")
                    self.assertEqual(self.request(cal), {"session_id": "focus-session"})
                    self.assertNotIn("session_id", self.request(scan))
                    self.assertNotIn("calibration_id", self.request(scan))
                    self.result(cal, session_id="focus-session", calibration_id="new", message="applied")
                    self.assertEqual(self.state.resolved_output_values[message.id], "applied")
                    link = self.request(scan)["focus_id"]
                    self.assertRegex(link, r"^[a-f0-9]{32}$")
                    self.assertEqual(self.request(scan), dict(session_id="focus-session",
                                                               calibration_id="new", focus_id=link))
                    self.assertNotIn("session_id", self.request(upload))
                    self.result(scan, session_id="scan-session")
                    self.assertEqual(self.request(upload), dict(session_id="scan-session", focus_id=link))

    def test_reject_reuse_from_ambiguous_or_stale_silicon_calibration(self):
        af = node(FOCUS)
        second = node(FOCUS)
        cal = node(CALIBRATION, af)
        grid, line = sorted(SCANS)
        scan = node(line, cal)
        for graph in [
            (node(CALIBRATION, session_id="old"),),
            (af, node(CALIBRATION, af, session_id="old")),
            (af, second, node(CALIBRATION, af, second)),
            (af, cal, node(CALIBRATION, af)),
            (af, cal, node(line, af)),
            (af, cal, node(line, cal, af)),
            (af, cal, node(grid, cal, session_id="old")),
            (af, cal, node(grid, cal, calibration_id="old")),
            (af, node(grid, af, calibration_id="old")),
            (af, cal, scan, node(grid, cal)),
            (af, cal, scan, node(TRANSFER, af)),
            (af, cal, scan, node(TRANSFER, cal)),
            (af, cal, scan, node(TRANSFER, scan, cal)),
        ]:
            with self.subTest(graph=[t.operation_id for t in graph]), self.assertRaises(ValueError):
                bind_campaign(campaign(*graph))

    def test_legacy_direct_transfer_and_model_share_output(self):
        af = node(FOCUS, focus_id="a"*32)
        af, upload, model = self.bind(af, node(TRANSFER, af, focus_id="a"*32),
                                      node(next(iter(MODELS)), af))
        link = self.request(af)["focus_id"]
        self.result(af, session_id="focus-session")
        self.assertEqual(self.request(upload), {"focus_id": link, "session_id": "focus-session"})
        self.assertEqual(self.request(model), {"session_id": "focus-session"})

    def test_no_upload_and_saved_session_remain_independent(self):
        af = node(FOCUS)
        af, scan, idle, saved = self.bind(af, node(next(iter(SCANS)), af),
                                         node(TRANSFER), node(TRANSFER, session_id="saved"))
        self.assertEqual(self.request(af), {})
        self.result(af, session_id="focus-session")
        self.assertEqual(self.request(scan), {"session_id": "focus-session"})
        self.assertEqual(self.request(idle), {"focus_id": "unlinked"})
        self.assertEqual(self.request(saved), {"session_id": "saved"})
        picker, = self.bind(node(TRANSFER))
        self.assertEqual(self.request(picker), {})

    def test_fixed_height_scan_can_stand_alone_or_feed_a_transfer(self):
        for operation in SCANS:
            scan, = self.bind(node(operation))
            self.assertEqual(self.request(scan), {})
            scan = node(operation)
            scan, upload = self.bind(scan, node(TRANSFER, scan))
            link = self.request(scan)["focus_id"]
            self.result(scan, session_id="current-scan")
            self.assertEqual(self.request(upload), {"focus_id": link, "session_id": "current-scan"})

    def test_reject_ambiguous_or_unlinked_physical_steps(self):
        cal = node(CALIBRATION)
        af = node(FOCUS)
        grid, line = sorted(SCANS)
        scan = node(grid, af)
        second = node(FOCUS)
        for graph in [
            (af, node(line)), (node(grid, session_id="old"),), (cal, af),
            (node(line, calibration_id="old"),), (cal, node(grid)),
            (af, second, node(line, af, second)), (af, scan, node(line, af)),
            (af, scan, node(TRANSFER, af)), (af, scan, node(TRANSFER, af, scan)),
            (af, node(grid, af, session_id="old")), (af, scan, node(TRANSFER, scan, session_id="old")),
            (cal, node(FOCUS, cal, calibration_id="old")),
            (af, scan, node(next(iter(MODELS)), scan, session_id="old")),
        ]:
            with self.subTest(graph=[t.operation_id for t in graph]), self.assertRaises(ValueError):
                bind_campaign(campaign(*graph))

    def test_competing_output_mapping_rejected(self):
        af = node(FOCUS)
        scan = node(next(iter(SCANS)), af, session_id="")
        source = Value(id=scan.input.values[0].id, var="message")
        af.output = Output(schema={"type": "object"}, values=[source])
        with self.assertRaisesRegex(ValueError, "session_id"):
            bind_campaign(campaign(af, scan))


if __name__ == "__main__":
    unittest.main()
