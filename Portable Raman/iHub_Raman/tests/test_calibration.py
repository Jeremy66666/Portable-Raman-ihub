"""Check silicon rejection diagnostics independently of archived instrument files."""
import unittest

from raman import calibration


class SiliconDiagnostics(unittest.TestCase):
    def test_low_signal_reports_measured_snr_and_threshold(self):
        signal = [0.] * len(calibration._BASE)
        signal[169] = 3.28
        for fit in (False, True):
            with self.subTest(fit=fit), self.assertRaisesRegex(
                    ValueError, r"Silicon peak is too weak above the local background\. SNR 3\.28 \(minimum 12\)\."):
                calibration.propose(calibration._BASE, signal, None, fit=fit)

    def test_low_contrast_explains_rejection_even_when_snr_passes(self):
        signal = [1000.] * len(calibration._BASE)
        signal[169] += 50.
        with self.assertRaisesRegex(ValueError, r"SNR 50\.00 .*Peak height 50\.0 counts \(minimum 100\.0"):
            calibration.propose(calibration._BASE, signal, None)
