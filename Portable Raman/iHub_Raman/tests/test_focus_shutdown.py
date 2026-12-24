"""OFF event validation only. No device, acquisition or transfer."""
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
