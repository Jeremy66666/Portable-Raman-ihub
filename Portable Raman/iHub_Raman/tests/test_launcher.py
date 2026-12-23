"""Only isolated Win32 events are real. Never launch the UI or contact an instrument."""
from contextlib import nullcontext
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from raman import desktop
import start_portable as launcher


class DesktopTests(unittest.TestCase):
    def test_session_lock_and_reopen(self):
        key = rf"Local\RamanTest_{os.getpid()}"
        with patch.object(desktop, "STATION", key):
            self.assertFalse(desktop.running())
            with desktop.unique(key) as first:
                self.assertTrue(first)
                self.assertTrue(desktop.running())
                with desktop.unique(key) as second:
                    self.assertFalse(second)
            self.assertFalse(desktop.running())
            with desktop.unique(key) as retry:
                self.assertTrue(retry)

    def test_connection_signal_is_reset_on_disconnect(self):
        key = rf"Local\RamanTestEvent_{os.getpid()}"
        with desktop.Signal(key, manual=True) as reader, desktop.Signal(key, manual=True) as writer:
            self.assertFalse(reader.wait())
            writer.set()
            self.assertTrue(reader.wait())
            self.assertTrue(reader.wait())
            writer.set(False)
            self.assertFalse(reader.wait())


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.report = self.enterContext(patch.object(launcher, "report"))
        self.services = self.enterContext(patch.object(launcher, "ensure_services"))
        self.viewer = self.enterContext(patch.object(launcher, "viewer_running", return_value=False))
        self.session = self.enterContext(patch.object(launcher, "local_session"))
        self.hub = self.session.return_value.__enter__.return_value
        self.subscribe = self.enterContext(patch.object(launcher, "ensure_subscription"))
        self.wait_online = self.enterContext(patch.object(launcher, "wait_online"))
        self.spawn = self.enterContext(patch.object(launcher, "background"))
        self.browse = self.enterContext(patch.object(os, "startfile"))
        self.globus = self.enterContext(patch.object(launcher, "globus_running", return_value=True))
        self.active = self.enterContext(patch.object(launcher, "running", return_value=True))
        self.lock = self.enterContext(patch.object(launcher, "unique"))
        self.lock.return_value.__enter__.return_value = True
        self.online, self.restore, self.request, self.ack, self.done, self.ok = (
            Mock(spec_set=desktop.Signal) for _ in range(6))
        for event in (self.online, self.ack, self.done, self.ok):
            event.wait.return_value = True
        signals = {desktop.ONLINE: self.online, desktop.RESTORE: self.restore}
        self.enterContext(patch.object(launcher, "Signal", side_effect=lambda name, **kw:
                                       nullcontext(signals[name])))
        self.enterContext(patch.object(launcher, "usb_signals", return_value=nullcontext(
            (self.request, self.ack, self.done, self.ok))))
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(launcher, "LOG", Path(folder)/"test.log"))

    def test_full_launch_reuses_existing_controller(self):
        launcher.launch()
        self.browse.assert_called_once_with(desktop.PROJECT)
        self.services.assert_called_once()
        self.subscribe.assert_called_once_with(self.hub, self.report)
        self.wait_online.assert_called_once_with(self.hub, self.report, started=None)
        self.restore.set.assert_called_once_with()
        self.spawn.assert_not_called()
        for event in (self.request, self.ack, self.done, self.ok):
            self.assertEqual(event.mock_calls, [])

    def test_new_window_owns_its_background_check(self):
        self.active.side_effect = [False, False, True]
        launcher.launch()
        self.assertEqual(self.spawn.call_args.args[0][-1], launcher.ROOT / "station.py")
        self.request.set.assert_not_called()
        self.wait_online.assert_called_once()
        self.browse.assert_called_once_with(desktop.PROJECT)

    def test_viewer_allows_web_access_without_usb(self):
        self.viewer.return_value = True
        self.active.side_effect = [False, False, True]
        launcher.launch()
        self.assertEqual(self.spawn.call_args.args[0][-1], "--wait-for-usb")
        self.request.set.assert_not_called()
        self.browse.assert_called_once_with(desktop.PROJECT)

    def test_start_without_browser(self):
        self.active.side_effect = [False, True]
        with patch.object(launcher.time, "time", return_value=1234):
            launcher.launch(browser=False)
        self.browse.assert_not_called()
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args[0],
                         [launcher.APP, "-E", "-s", "-B", "-X", "utf8", launcher.ROOT / "station.py",
                          "--launcher-check"])
        self.wait_online.assert_called_once_with(self.hub, self.report, started=1234)

    def test_duplicate_click_during_startup(self):
        self.lock.return_value.__enter__.return_value = False
        with self.assertRaisesRegex(RuntimeError, "already in progress"):
            launcher.launch()
        self.services.assert_not_called()
        self.session.assert_not_called()
        self.spawn.assert_not_called()
        self.browse.assert_not_called()

    def test_globus_unavailable_keeps_local_operation(self):
        self.globus.side_effect = OSError("No process information")
        launcher.launch()
        self.assertEqual(self.online.wait.call_args_list, [call(300), call()])
        self.browse.assert_called_once()

    def test_missing_globus_process_starts_in_background(self):
        self.globus.side_effect = [False, True]
        with patch.object(Path, "is_file", return_value=True), patch.object(launcher.time, "sleep"):
            launcher.launch()
        self.spawn.assert_called_once_with([launcher.GLOBUS, "/bg"])

    def test_controller_failure_blocks_success(self):
        self.online.wait.return_value = False
        self.active.return_value = False
        self.spawn.return_value.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "closed during startup"):
            launcher.launch()
        self.browse.assert_not_called()

    def test_broker_timeout_is_not_reported_as_ready(self):
        self.online.wait.return_value = False
        with patch.object(launcher.time, "monotonic", side_effect=[0, 60]):
            with self.assertRaisesRegex(RuntimeError, "not connected"):
                launcher.launch()
        self.browse.assert_not_called()

    def test_explicit_diagnostic_requires_usb_and_clears_request(self):
        self.ok.wait.return_value = False
        with self.assertRaisesRegex(RuntimeError, "USB readiness not confirmed"):
            launcher.launch(browser=False)
        self.assertEqual(self.request.set.call_args_list, [call(False), call(), call(False)])
        self.wait_online.assert_not_called()
        self.browse.assert_not_called()

    def test_maintenance_never_requests_usb(self):
        self.active.side_effect = [False, True]
        launcher.launch(maintenance=True)
        self.assertEqual(self.spawn.call_args.args[0][-1], "--wait-for-usb")
        self.viewer.assert_not_called()
        self.globus.assert_not_called()
        self.browse.assert_not_called()
        for event in (self.request, self.ack, self.done, self.ok):
            self.assertEqual(event.mock_calls, [])

    def test_bad_service_health_stops_launch(self):
        self.services.side_effect = RuntimeError("Check Docker Desktop.")
        with self.assertRaisesRegex(RuntimeError, "Docker Desktop"):
            launcher.launch()
        self.spawn.assert_not_called()
        self.browse.assert_not_called()
