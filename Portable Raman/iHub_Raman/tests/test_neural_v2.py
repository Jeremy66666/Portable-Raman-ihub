"""Offline tests. No controller, SDK, instrument or model files required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import numpy as np
    import torch
except ImportError:
    torch = None


@unittest.skipIf(torch is None, "Use the ML environment")
class TestNeuralV2(unittest.TestCase):
    def setUp(self):
        from raman import ml_neural_v2
        self.ml = ml_neural_v2
        torch.set_num_threads(1)

    def test_calibrated_grid_and_independent_predictions(self):
        from sklearn.preprocessing import StandardScaler
        net = self.ml.networks
        a = np.arange(1436, dtype=np.float32)
        x = np.stack((a, a[::-1], a * 3 + 2))
        scaler = StandardScaler().fit(x[:2])
        for method in ("standard", "minmax"):
            full = net.normalize(x, method, scaler)
            self.assertEqual(full.dtype, np.float32)
            np.testing.assert_allclose(full[0], net.normalize(x[:1], method, scaler)[0])
        for name in ("cnn_v2", "transformer_v2"):
            model = net.build(name).eval()
            with torch.inference_mode():
                pred = model(torch.from_numpy(full))
                self.assertEqual(pred.shape, (3, 3))
                torch.testing.assert_close(pred[:1], model(torch.from_numpy(full[:1])), atol=1e-5, rtol=1e-5)
        with self.assertRaises(ValueError):
            net.normalize(x[:, :-1], "minmax", scaler)
        with self.assertRaises(ValueError):
            net.normalize(x, "n/a", scaler)

    def test_bad_weight_rejected_before_read(self):
        with TemporaryDirectory() as tmp, patch.object(self.ml.v2.ml_infer, "MODELS", Path(tmp)):
            folder = Path(tmp) / "neural_v2_1"
            folder.mkdir()
            for name in ("cnn_v2", "transformer_v2"):
                (folder / (name + ".pt")).write_bytes(b"not the trained checkpoint")
                with self.assertRaisesRegex(ValueError, "checkpoint"):
                    self.ml.load_network(name)

    def test_rejections_keep_order_and_never_publish_scores(self):
        import json
        v2 = self.ml.v2
        axis = json.loads(Path(v2.__file__).with_name("axis.json").read_bytes())
        dark = np.full(2048, 250, dtype=int)
        good = dark.copy()
        good[413:417] += 1300
        saturated = good.copy()
        saturated[200] = 65535
        payload = dict(shift_cm_1=axis, dark=dark, points=[dark, good, saturated, good])
        net = self.ml.networks.build("cnn_v2").eval()
        with (patch.object(self.ml, "load_network", return_value=(net, "minmax")),
              patch.object(v2, "load_model", return_value={"scaler": None}),
              patch.object(v2, "project", return_value=(None, [1, 2])),
              patch.object(v2, "quality", return_value=["", "outside training range"])):
            rows = self.ml.infer("cnn_v2", payload)["rows"]
        self.assertEqual([r["reason"] for r in rows],
                         ["low signal", "", "ADC saturation", "outside training range"])
        self.assertEqual(len(rows[1]["scores"]), 3)
        self.assertEqual(len(rows[3]["raw_scores"]), 3)
        for i in (0, 2, 3):
            self.assertIsNone(rows[i]["scores"])
