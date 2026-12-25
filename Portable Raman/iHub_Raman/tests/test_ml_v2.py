"""Numerical tests run under Machine_Learning/.venv, independent of the controller SDK."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from tempfile import TemporaryDirectory

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, "Use the standalone ML environment")
class RamanAxes(unittest.TestCase):
    def setUp(self):
        from raman import ml_v2
        self.ml = ml_v2
        self.axis = np.array(json.loads(Path(ml_v2.__file__).with_name("axis.json").read_bytes()))

    def test_non_linear_grid_and_corrected_peaks(self):
        for offset in (0, 6.213):
            a = self.axis + offset
            for i, peak in enumerate(self.ml.CENTERS):
                x = np.exp(-.5*((a-peak)/5)**2)
                aligned = self.ml.align([x[90:]], a)
                self.assertLessEqual(abs(self.ml.GRID[aligned.argmax()]-peak), 2)
                self.assertGreater(self.ml.peak_features(aligned)[0, 3*i], .9)

    def test_reject_bad_axes_no_extrapolation(self):
        for axis in [self.axis[::-1], self.axis+30., self.axis-39., self.axis[:-1],
                     self.axis*np.nan, [1]*2048]:
            with self.assertRaises(ValueError):
                self.ml.axis_array(axis)

    def test_only_one_dark_subtraction_and_rejection(self):
        raw = np.zeros(2048, dtype=int) + 310
        raw[480:485] = 1500
        dark = np.arange(2048, dtype=int) % 103 + 250
        row, reason = self.ml.correct(raw, dark)
        self.assertFalse(reason)
        expected, _ = self.ml.ml_infer.preprocess((raw-dark).tolist())
        np.testing.assert_allclose(row, expected, atol=.001)
        self.assertEqual(self.ml.correct(dark, dark)[1], "low signal")
        raw[3] = 65535
        self.assertEqual(self.ml.correct(raw, dark)[1], "ADC saturation")

    def test_shape_check_is_independent_of_brightness_and_pca(self):
        training = np.array([[0., 1., 2., 1.]])
        model = dict(references=self.ml.unit_shapes(training), min_similarity=.55, recon_limit=4.)
        examples = np.vstack([training*30+100, -training, training])
        reasons = self.ml.quality(examples, [2., 1., 9.], model)
        self.assertEqual(reasons[0], "")
        self.assertIn("spectral shape", reasons[1])
        self.assertIn("PCA", reasons[2])

    def test_integrity_before_loading(self):
        with TemporaryDirectory() as tmp, patch.object(self.ml.ml_infer, "MODELS", Path(tmp)):
            f = Path(tmp)/"pca_svm_v2_1"/"model.joblib"
            f.parent.mkdir()
            f.write_bytes(b"mismatch")
            with self.assertRaisesRegex(ValueError, "checksum"):
                self.ml.load_model()
