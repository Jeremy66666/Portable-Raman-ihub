"""Offline shutdown validation with event logs and a substitute SDK."""
import os
import unittest

from raman.focus_light import (first_query_timing, off_history, off_summary,
                               retry_readback_only, verified_interval)
from raman.spectrometer import Power, clean_manual_off


class FinalFocusShutdown(unittest.TestCase):
    def setUp(self):
        self.steps = [
            "0 ms Manual laser 3", "10 ms getLDPowerEnable=0", "20 ms Preset accepted 3",
            "30 ms getLDPower=3", "40 ms ON command accepted", "50 ms Preset reapplied after ON 3",
            "60 ms getLDPower=3", "70 ms getLDPowerEnable=1", "80 ms Manual control active",
            "980 ms Auto Focus final frame acquired",
            "1000 ms OFF command accepted", "1020 ms OFF command accepted",
            "1080 ms Auto Focus first OFF query", "1097 ms getLDPowerEnable=0",
            "1117 ms getLDPowerEnable=0", "1118 ms Detector frames completed 31",
            "1137 ms getLDPowerEnable=0", "1138 ms Auto Focus OFF recheck", "1157 ms getLDPowerEnable=0",
            "1177 ms getLDPowerEnable=0", "1217 ms getLDPower=1", "1237 ms getLDPowerEnable=0",
            "1238 ms LOW restored while disabled"]

    def valid(self, steps, **options):
        return verified_interval(steps, Power.HIGH, 31, live=True, **options)

    def test_pair_is_final_focus_only(self):
        self.assertTrue(self.valid(self.steps))
        self.assertFalse(clean_manual_off(self.steps, Power.HIGH))
        self.assertEqual(first_query_timing(off_history(self.steps)),
                         dict(second_off_ack_ms=20, first_off_query_ms=80, first_off_reply_ms=97))
        for i in range(9, len(self.steps)):
            with self.subTest(missing=self.steps[i]):
                self.assertFalse(self.valid(self.steps[:i] + self.steps[i+1:]))

    def test_late_reply_does_not_cover_early_query(self):
        self.steps[12] = "1079 ms Auto Focus first OFF query"
        self.assertFalse(self.valid(self.steps))
        self.steps[12] = "1021 ms Auto Focus OFF wait interrupted"
        self.assertFalse(self.valid(self.steps))
        self.assertTrue(self.valid(self.steps, cancelled=True))

    def test_on_or_failed_command_is_latched(self):
        for i in (13, 14, 16, 18, 19, 21):
            changed = self.steps.copy()
            changed[i] = changed[i].replace("Enable=0", "Enable=1")
            self.assertFalse(self.valid(changed))
        self.steps.insert(11, "1010 ms ERROR USB2_setLDPowerEnable(OFF)")
        self.assertFalse(self.valid(self.steps))

    def test_sweep_end_cannot_approve_a_repeat_or_skip_shutdown_evidence(self):
        self.steps[9] = "980 ms Auto Focus sweep ended"
        self.assertTrue(self.valid(self.steps, sweep_end=True))
        self.assertFalse(self.valid(self.steps))
        self.assertFalse(clean_manual_off(self.steps, Power.HIGH))
        for i in (9, 10, 11, 12, 13, 14, 16, 17, 18, 22):
            with self.subTest(i=i):
                self.assertFalse(self.valid(self.steps[:i] + self.steps[i+1:], sweep_end=True))
        for i, event in ((12, "1079 ms Auto Focus first OFF query"),
                         (13, "1097 ms getLDPowerEnable=1"),
                         (15, "1118 ms Detector frames completed 32")):
            changed = self.steps.copy()
            changed[i] = event
            self.assertFalse(self.valid(changed, sweep_end=True))

    def test_retry_can_only_recover_data_after_local_review(self):
        reason = "Laser OFF not confirmed after enable check (enable=1)"
        steps = self.steps[:13] + ["1097 ms getLDPowerEnable=1", "1098 ms ERROR " + reason,
                                  "1118 ms OFF command accepted", "1134 ms getLDPowerEnable=0",
                                  "1154 ms getLDPowerEnable=0", "1155 ms Detector frames completed 31",
                                  "1175 ms getLDPowerEnable=0"] + self.steps[19:]
        record = dict(power="HIGH", power_code=3, frames=31, frame_limit=31, off_verified=False,
                      stream_error=f"Hamamatsu {reason}. Final SDK readback OFF. Verify at the instrument.")
        self.assertFalse(self.valid(steps))
        self.assertTrue(retry_readback_only(steps, record))
        self.assertFalse(retry_readback_only(steps[:-1], record))
        for detail in ("ON at +97 ms", "first query at +80 ms", "retry accepted at +118 ms"):
            self.assertIn(detail, off_summary(steps))


@unittest.skipUnless(os.name == 'nt', 'Windows PowerShell required')
class InconclusiveSweep(unittest.TestCase):
    """Use the actual control pipe and a compiled test SDK, never the hardware DLL."""

    def run_sweep(self, case, *, cancel_at_end=False, fine=False):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from raman import focus, workflow as w, spectrometer as spec
        from raman.focus_light import FocusLight
        from raman.zero_focus import ZeroPlan
        from tests.test_integration_driver import _TIMED_HOST, _TIMED_SDK
        from tests.test_workflow import FastCancel
        from tests.test_zero_search import Stage

        folder = Path(self.enterContext(tempfile.TemporaryDirectory())) / w.session_id()
        plan = ZeroPlan(dict(X=0., Y=0., Z=0.), maximum=.16, step=.04, power="HIGH")
        stage = Stage(plan)
        stage.move = lambda a, p, **kw: Stage.move(stage, a, p)
        cancel = FastCancel()
        light = FocusLight(folder, plan, cancel, lambda: True, lambda **kw: None)
        self.enterContext(patch.object(spec, "_HOST", _TIMED_HOST))
        self.enterContext(patch.dict(os.environ, TEST_SDK=_TIMED_SDK.replace("resolution = 14", "resolution = 16"),
                                     TEST_CASE=case, TEST_US="100000", TEST_POWER="3"))
        self.enterContext(patch.object(w, "ID", ("TEST", "0123")))
        self.enterContext(patch.object(w, "DLL", __file__))
        self.enterContext(patch.object(w, "Kinesis", return_value=stage))

        def report(**event):
            if cancel_at_end and event.get("frame") and light.count == 5:
                cancel.set()

        if fine:
            # Select the middle coarse sample, then let the real fine search reject the flat frames.
            self.enterContext(patch.object(focus, "choose", return_value=2))
        exc = focus.FocusUnconfirmed if case == "delayed" else RuntimeError
        if cancel_at_end:
            exc = InterruptedError
        with self.assertRaises(exc):
            w.acquire(folder, plan, False, cancel, report, light=light,
                      reviewed_home={"counts": {axis: 0 for axis in "XYZ"}})
        self.assertFalse((folder/"completion.json").exists())
        self.assertFalse((folder/"point_0001.json").exists())
        self.assertFalse((folder/"unchecked_repeat.json").exists())
        count = 16 if fine else 5
        self.assertEqual(len(list(folder.glob("focus_*.json"))), count)
        self.assertEqual(light.count, count)
        self.assertEqual(len(stage.moves), count - 1)
        self.assertEqual(light.marker.exists(), case == "on_after_pair")
        return json.loads((folder/"incomplete.json").read_bytes())

    def test_no_peak_at_end_of_coarse_sweep(self):
        result = self.run_sweep("delayed")
        self.assertEqual(result["status"], "FOCUS_UNCONFIRMED")
        self.assertIn("no supported peak", result["focus_note"])
        light = result["illumination"]
        self.assertTrue(light["off_verified"])
        self.assertFalse(light["stop_at_final_frame"])
        self.assertGreaterEqual(light["first_off_query_ms"], 80)
        self.assertEqual(len(light["off_history"]), 2)

    def test_real_on_readback_stays_latched_even_after_retry(self):
        result = self.run_sweep("on_after_pair")
        self.assertEqual(result["status"], "FAILED")
        self.assertFalse(result["illumination"]["off_verified"])
        self.assertIn("enable=1", result["shutdown_error"])
        self.assertIn("no supported peak", result["focus_note"])

    def test_unconfirmed_fine_sweep_does_not_request_a_repeat(self):
        result = self.run_sweep("delayed", fine=True)
        self.assertEqual(result["status"], "FOCUS_UNCONFIRMED")
        self.assertEqual((result["fine_saved"], result["repeat_saved"]), (11, 0))
        self.assertTrue(result["illumination"]["off_verified"])
        self.assertGreaterEqual(result["illumination"]["first_off_query_ms"], 80)

    def test_explicit_stop_at_coarse_boundary_still_uses_immediate_off(self):
        result = self.run_sweep("live", cancel_at_end=True)
        self.assertEqual(result["status"], "STOPPED")
        self.assertNotIn("first_off_query_ms", result["illumination"])
        self.assertEqual(len(result["illumination"]["off_history"]), 1)
