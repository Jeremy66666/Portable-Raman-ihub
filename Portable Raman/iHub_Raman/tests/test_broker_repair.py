"""Offline launch checks. Do not connect to Docker, iHub or the instrument."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from raman import desktop, hub_health as health


class BrokerRepairTests(unittest.TestCase):
    def setUp(self):
        self.hub = health.Hub()
        self.report = Mock()
        self.good = dict(health._EXPECTED, status="connected", autoConnectEnabled=True,
                         username="portable_raman")
        self.seed = dict(self.good, orchestratorUrl="http://ihub-campaign-orchestrator:8000")
        stack = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(health, "STACK", stack))
        self.env = stack / ".env"
        self.env.write_text("BROKER_PASSWORD=unused\nORCHESTRATOR_API_KEY=local-test-only\n",
                            encoding="utf-8-sig")
        self.idle = self.enterContext(patch.object(desktop, "running", return_value=False))
        self.enterContext(patch.object(health, "local_context", return_value={}))
        self.enterContext(patch.object(health, "subscription", return_value=(1, 0)))

    def test_healthy_launch_and_normal_status_are_read_only(self):
        self.env.unlink()
        self.hub.request = Mock(return_value=self.good)
        health.ensure_subscription(self.hub, self.report)
        self.hub.request.assert_called_once_with("GET", "brokers/2")
        self.hub.request = Mock(return_value=self.seed)
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            self.hub.broker()
        self.hub.request.assert_called_once_with("GET", "brokers/2")

    def test_seeded_address_and_key_are_restored_in_one_request(self):
        get = call("GET", "brokers/2")
        runs = call("GET", "campaign/runs?status=ACTIVE&limit=100")
        update = call("PATCH", "brokers/2",
                      payload={"orchestratorUrl": "http://portable-raman-orchestrator:8000",
                               "orchestratorApiKey": "local-test-only"})
        for active in ([], [dict(broker_id=1, orchestrator_url=health._SHARED_URL)]):
            self.hub.request = Mock(side_effect=[self.seed, active, self.seed, True, self.good, self.good])
            health.ensure_subscription(self.hub, self.report)
            health.ensure_subscription(self.hub, self.report)
            self.assertEqual(self.hub.request.call_args_list, [get, runs, get, update, get, get])
            self.assertNotIn("local-test-only", str(self.report.mock_calls))

    def assert_no_changes(self, *replies):
        self.hub.request = Mock(side_effect=replies)
        with self.assertRaises(RuntimeError):
            health.ensure_subscription(self.hub, self.report)
        self.assertTrue(all(c.args[0] == "GET" for c in self.hub.request.call_args_list))

    def test_unknown_identity_or_url_never_repaired(self):
        for field, value in dict(id=1, label="Other", hostIP="ihub-broker", port=5672,
                                 protocol="amqp", project_id=None, status=None, username="shared",
                                 orchestratorUrl="http://unknown:8000").items():
            with self.subTest(field=field):
                self.assert_no_changes(dict(self.seed, **{field: value}))
        self.assert_no_changes(self.seed, [], dict(self.seed, label="Changed"))
        self.assert_no_changes(self.seed, [], self.good)

    def test_missing_or_ambiguous_key_does_not_restore_url_alone(self):
        self.env.unlink()
        self.assert_no_changes(self.seed, [], self.seed)
        for text in ("", "ORCHESTRATOR_API_KEY=", "ORCHESTRATOR_API_KEY=$SHARED",
                     "ORCHESTRATOR_API_KEY=one\nORCHESTRATOR_API_KEY=two"):
            self.env.write_text(text, encoding="utf-8")
            self.assert_no_changes(self.seed, [], self.seed)

    def test_wrong_account_after_update_blocks_launch(self):
        self.hub.request = Mock(side_effect=[
            self.seed, [], self.seed, True, dict(self.good, username="shared")])
        with self.assertRaisesRegex(RuntimeError, "account changed"):
            health.ensure_subscription(self.hub, self.report)

    def test_busy_or_inconclusive_checks_never_write(self):
        shared = dict(broker_id=1, orchestrator_url=health._SHARED_URL)
        for active in ([dict(shared, broker_id=2)], [dict(shared, broker_id=True)],
                       [shared] * 100, [{}], None, {}, RuntimeError("timeout")):
            self.assert_no_changes(self.seed, active)
        for states in ([True], [False, True]):
            self.idle.side_effect = states
            self.assert_no_changes(self.seed, [], self.seed)

    def test_failed_write_or_wrong_readback_blocks_startup(self):
        for tail in ([RuntimeError("timeout")], [True, self.seed], [True, dict(self.good, id=1)]):
            self.hub.request = Mock(side_effect=[self.seed, [], self.seed, *tail])
            with self.assertRaises(RuntimeError):
                health.ensure_subscription(self.hub, self.report)
            self.assertEqual(sum(c.args[0] == "PATCH" for c in self.hub.request.call_args_list), 1)

    def test_http_payload_and_conflict_handling(self):
        conn = self.enterContext(patch.object(health, "HTTPConnection")).return_value
        response = conn.getresponse.return_value
        response.status = 409
        response.read.return_value = b"already connected"
        payload = {"orchestratorUrl": self.good["orchestratorUrl"]}
        with self.assertRaisesRegex(RuntimeError, "409"):
            self.hub.request("PATCH", "brokers/2", payload=payload)
        self.assertEqual(conn.request.call_args.args, ("PATCH", "/api/v1/brokers/2"))
        options = conn.request.call_args.kwargs
        self.assertEqual(json.loads(options["body"]), payload)
        self.assertEqual(options["headers"]["Content-Type"], "application/json")
        self.assertFalse(self.hub.request("PATCH", "brokers/connect/2"))
        self.assertNotIn("Content-Type", conn.request.call_args.kwargs["headers"])
