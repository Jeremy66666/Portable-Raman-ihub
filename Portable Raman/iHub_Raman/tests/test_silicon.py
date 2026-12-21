"""Synthetic spectra on the saved station axis. No device imports or connections."""
import json
import math
from pathlib import Path
import random
import unittest

from raman.silicon import analyze


AXIS = json.loads((Path(__file__).resolve().parents[1] / "raman/axis.json").read_text())
PIXEL = min(range(len(AXIS)), key=lambda i: abs(AXIS[i] - 520.7))


def gaussian(x, center, sigma):
    return math.exp(-0.5 * ((x - center) / sigma) ** 2)


def frames(height=450, center=520.7, sigma=4, noise=6, slope=0.0):
    rng = random.Random(18)
    dark = [3800 + rng.randint(-4, 4) for _ in AXIS]
    raw = [round(d + 1250 + slope * (x - 520.7)
                 + height * gaussian(x, center, sigma) + rng.gauss(0, noise))
           for x, d in zip(AXIS, dark)]
    return raw, dark


class SiliconTests(unittest.TestCase):
    def check(self, raw, dark, *, detected=False, axis=AXIS, saturation=65535):
        result = analyze(axis, raw, dark, saturation)
        json.dumps(result, allow_nan=False)
        self.assertIs(result["detected"], detected, result)
        self.assertTrue(result["summary"])
        self.assertIsInstance(result["snr"], float)
        if not detected:
            self.assertIsNone(result["peak_cm_1"])
        return result

    def test_synthetic_peak_on_sloping_background(self):
        for slope in (-0.3, 0, 2.0):
            with self.subTest(slope=slope):
                raw, dark = frames(slope=slope)
                result = self.check(raw, dark, detected=True)
                # The nominal center lies between two detector pixels.
                self.assertIn(result["peak_cm_1"], AXIS[PIXEL:PIXEL + 2])
                self.assertGreater(result["snr"], 6)
                self.assertAlmostEqual(result["fwhm_cm_1"], 9.4, delta=2)

    def test_shifted_peak_and_off_target_line(self):
        self.check(*frames(center=526), detected=True)
        for center in (490, 507, 534, 1002):
            with self.subTest(center=center):
                self.check(*frames(height=19000, center=center))

    def test_isolated_spikes_and_two_pixel_artifact(self):
        for width in (1, 2):
            raw, dark = frames(height=0)
            for i in range(PIXEL, PIXEL + width):
                raw[i] += 30000
            self.check(raw, dark)

    def test_dark_structure_cancels(self):
        dark, _ = frames()
        self.check([v + 200 for v in dark], dark)

    def test_broad_background_and_drift_without_a_line(self):
        for sigma in (17, 40, 200):
            with self.subTest(sigma=sigma):
                self.check(*frames(height=4000, sigma=sigma, slope=1.6))
        self.check(*frames(height=0, slope=-0.3))

    def test_weak_signal_and_high_noise(self):
        self.check(*frames(height=20, noise=30))
        raw, dark = frames(height=0, noise=0)
        for i, x in enumerate(AXIS):
            if 25 <= abs(x - 520.7) <= 65:
                raw[i] += 10 if i % 2 else -10
        raw[PIXEL - 1:PIXEL + 2] = [raw[PIXEL - 1] + 60, raw[PIXEL] + 75, raw[PIXEL + 1] + 60]
        result = self.check(raw, dark)
        self.assertEqual(result["reason"], "weak")
        self.assertLess(result["snr"], 6.0)

    def test_saturation_in_either_frame_rejects_entire_pair(self):
        for frame in (0, 1):
            pair = frames()
            pair[frame][-1] = 16383
            self.assertEqual(self.check(*pair, saturation=16383)["reason"], "saturated")

    def test_bad_inputs_and_incomplete_axis(self):
        raw, dark = frames()
        self.check(raw[:-1], dark)
        self.check(raw, dark, axis=AXIS[::-1])
        self.check(raw, dark, saturation=0)
        self.check(raw[:PIXEL], dark[:PIXEL], axis=AXIS[:PIXEL])
        raw[0] = float("nan")
        self.check(raw, dark)
