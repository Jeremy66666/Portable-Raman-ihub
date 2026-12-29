"""Pure classifier QC contracts. Run in the Machine_Learning environment."""
import importlib.util
import unittest

if not all(importlib.util.find_spec(name) for name in ("numpy", "scipy")):
    raise unittest.SkipTest("Requires the isolated ML environment")

import numpy as np
from raman import ml_pure_qc as qc


class WaterQC(unittest.TestCase):
    def test_detector_contrast_rejects_common_offset_and_isolated_spikes(self):
        axis = np.linspace(64, 3240, 2048)
        delta = np.full(axis.shape, 90.)
        delta[58] += 800
        self.assertEqual(qc.edge_contrast(delta, axis), 0)
        delta[(axis >= 120) & (axis < 230)] += 60
        self.assertEqual(qc.edge_contrast(delta, axis), 60)
        self.assertEqual(qc.edge_contrast(-delta, axis), -60)
        self.assertIsNone(qc.edge_contrast(delta, axis + 240))

    def assess(self, edge, *, votes=(2, 2, 2), broad=0.2, band=0., error=0.):
        x = np.array([[0., 1., 0.]])
        ref = qc.ml_v2.unit_shapes(x)
        pack = dict(version=qc.VERSION, labels=qc.LABELS, min_similarity=.5,
                    recon_limit=2., references=np.vstack((ref, -ref, ref)),
                    water_qc=dict(features=qc.FEATURES, center=[1, 1, 0, 1],
                                  scale=[1]*4, limit=4., broad_min=1.))
        predictions = dict(zip(qc.MODELS, ([v] for v in votes)))
        obs = np.array([[1., 1., band, 1., broad, 2.]])
        return qc.screen(x, obs, pack, predictions, [error], edge_counts=[edge],
                         report_individual=True)[0]

    def test_weak_blank_and_dark_like_rows(self):
        self.assertEqual(self.assess(qc.MIN_EDGE_COUNTS)["screening"], "PASS")
        for edge in (0, -90, qc.MIN_EDGE_COUNTS-0.5, None, float("nan")):
            self.assertNotEqual(self.assess(edge, broad=2.)["screening"], "PASS")
        self.assertIn("band_contrast", self.assess(90, band=5)["screening"])

    def test_disagreement_and_dye_protections(self):
        row = self.assess(0, votes=(0, 1, 2))
        self.assertEqual(row["screening"], "model disagreement")
        self.assertEqual(row["individual"]["pca_svm"], "PASS")
        self.assertIn("low dye similarity", row["individual"]["cnn"])
        self.assertIn("dark-like", row["individual"]["transformer"])
        self.assertIn("reconstruction", self.assess(0, votes=(0,)*3, error=3)["screening"])
