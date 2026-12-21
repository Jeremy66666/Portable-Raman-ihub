"""Offline startup checks. Never invoke Docker, the desktop or a network socket."""
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from raman import start_services as services


class StartServicesTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"COMPOSE_FILE": "unrelated.yml"}, clear=True))
        self.run = self.enterContext(patch.object(subprocess, "run", side_effect=self.command))
        self.desktop = self.enterContext(patch.object(subprocess, "Popen"))
        self.http = self.enterContext(patch.object(services.http.client, "HTTPConnection"))
        self.response = self.http.return_value.getresponse.return_value
        self.response.status = 200
        self.response.getheader.return_value = "1"
        self.clock = self.enterContext(patch.object(services, "time"))
        self.clock.monotonic.side_effect = range(0, 4000, 10)
        self.report = Mock()
        self.profile = "desktop-linux|npipe:////./pipe/dockerDesktopLinuxEngine"
        self.engines = iter(["linux"])
        self.owners = dict(services.OWNERS)
        self.states = {name: "running" for name in self.owners}
        self.states["ebl-worker"] = "exited"
        self.unhealthy = set()
        self.actions = []

    def command(self, args, *, env, cwd, **kwargs):
        self.assertEqual(cwd, services.STACK)
        self.assertNotIn("COMPOSE_FILE", env)
        exe, op, *params = args
        if op == "context":
            self.assertEqual(exe, services.DOCKER)
            return subprocess.CompletedProcess(args, 0, self.profile)
        self.assertEqual(env["DOCKER_CONTEXT"], "desktop-linux")
        if op == "/d":
            self.assertEqual(exe.name, "cmd.exe")
            self.assertEqual(params, ["/c", "Start_Services.cmd"])
            self.actions.append("dedicated")
            self.states.update(dict.fromkeys(services.DEDICATED, "running"))
            return subprocess.CompletedProcess(args, 0, "")
        self.assertEqual(exe, services.DOCKER)
        if op == "info":
            engine = next(self.engines)
            return subprocess.CompletedProcess(args, 0 if engine else 1, engine)
        if op == "start":
            self.actions.append(params)
            for name in params:
                self.assertIn(self.states[name], ("exited", "created"))
                self.states[name] = "running"
            return subprocess.CompletedProcess(args, 0, "")
        self.assertEqual(op, "ps")
        rows = []
        for name, state in self.states.items():
            project, folder = self.owners.get(name, ("another-project", "other-folder"))
            health = "unhealthy" if name in self.unhealthy else "healthy"
            rows.append(f"{name}|{state}|Up 1 minute ({health})|{project}|{folder}")
        return subprocess.CompletedProcess(args, 0, "\n".join(rows))

    def test_healthy_stack_only_probes(self):
        self.assertIsNone(services.ensure_services(self.report))
        self.assertEqual(self.actions, [])
        self.desktop.assert_not_called()
        self.http.assert_called_with("127.0.0.1", 8080, timeout=3)
        paths = [call.args[1] for call in self.http.return_value.request.call_args_list]
        self.assertEqual(paths, ["/api/v1/healthcheck/live", services.PROJECT_PATH])
        self.response.getheader.assert_called_once_with("X-Portable-Raman-UI")

    def test_cold_start_order_and_isolation(self):
        self.engines = iter(["", "", "linux"])
        del self.states["portable-raman-ui"]
        self.states["portable-raman-broker"] = "exited"
        self.states["ihub-database"] = "exited"
        self.states["ihub-server"] = "created"
        self.states["ihub-nginx"] = "exited"
        self.states["ihub-campaign-orchestrator"] = "exited"
        self.states["ihub-projects-volume-init"] = "exited"
        services.ensure_services(self.report)
        self.desktop.assert_called_once()
        self.assertEqual(self.desktop.call_args.args[0], [services.DESKTOP])
        self.assertEqual(self.actions, ["dedicated", ["ihub-database"], ["ihub-server"], ["ihub-nginx"]])

    def test_override_or_remote_context_never_starts_services(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://remote"}):
            with self.assertRaisesRegex(RuntimeError, "DOCKER_HOST"):
                services.ensure_services(self.report)
        self.run.assert_not_called()
        for endpoint in ["ssh://remote", "npipe:////remote/pipe/other"]:
            self.profile = "remote|" + endpoint
            with self.assertRaisesRegex(RuntimeError, "named-pipe"):
                services.ensure_services(self.report)
        self.desktop.assert_not_called()
        self.assertEqual(self.actions, [])

    def test_windows_engine_is_left_untouched(self):
        self.engines = iter(["windows"])
        with self.assertRaisesRegex(RuntimeError, "Linux"):
            services.ensure_services(self.report)
        self.desktop.assert_not_called()
        self.assertEqual(self.actions, [])

    def test_desktop_startup_timeout_is_bounded(self):
        self.engines = iter([""] * 25)
        with self.assertRaisesRegex(RuntimeError, "three minutes"):
            services.ensure_services(self.report)
        self.desktop.assert_called_once()
        self.assertEqual(self.actions, [])

    def test_transient_http_failure_is_retried(self):
        self.http.return_value.getresponse.side_effect = [
            ConnectionRefusedError(), self.response, self.response,
        ]
        services.ensure_services(self.report)
        self.assertEqual(self.http.return_value.close.call_count, 3)
        self.assertEqual(self.actions, [])

    def test_missing_shared_service_does_not_recreate_anything(self):
        del self.states["ihub-server"]
        del self.states["portable-raman-ui"]
        with self.assertRaisesRegex(RuntimeError, "Missing ihub-server"):
            services.ensure_services(self.report)
        self.assertEqual(self.actions, [])

    def test_other_installation_with_same_name_is_left_alone(self):
        self.states["ihub-server"] = "exited"
        self.owners["ihub-server"] = ("ihub-services", "another-directory")
        with self.assertRaisesRegex(RuntimeError, "installation folder"):
            services.ensure_services(self.report)
        self.assertEqual(self.actions, [])

    def test_unhealthy_service_times_out_without_restarting(self):
        self.unhealthy.add("portable-raman-orchestrator")
        with self.assertRaisesRegex(RuntimeError, "portable-raman-orchestrator"):
            services.ensure_services(self.report)
        self.http.assert_not_called()
        self.assertEqual(self.actions, [])

    def test_misdirected_project_never_declared_ready(self):
        self.response.getheader.return_value = None
        with self.assertRaisesRegex(RuntimeError, "project route"):
            services.ensure_services(self.report)

    def test_project_sign_in_redirect_needs_marker_and_is_not_followed(self):
        self.response.status = 302
        self.assertTrue(services._http_ready(services.PROJECT_PATH, project=True))
        self.http.return_value.request.assert_called_once()
        self.response.getheader.return_value = None
        self.assertFalse(services._http_ready(services.PROJECT_PATH, project=True))
