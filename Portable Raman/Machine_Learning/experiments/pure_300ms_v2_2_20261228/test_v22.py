"""Regression checks for the frozen run. Uses existing data read-only. No device calls."""
import csv
import json
from pathlib import Path
import sys
import unittest
from collections import Counter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import train_v22 as t
from train_v22 import qc, np, v2
from train_v22 import torch

torch.set_num_threads(2)
OUT = t.HERE / "run_01"


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


class GateChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = table(OUT / "split.csv")
        cls.held = table(OUT / "predictions.csv")
        cls.models = t.restore(OUT / "evaluation")
        cls.water = sorted((t.ROOT / "Data_Base/DI_Water").glob("*20x20*"))
        cls.x, cls.obs, _ = t.preprocess(cls.water[0])

    def test_split_and_acquisition_integrity(self):
        self.assertEqual(t.digest(OUT / "split.csv"), t.digest(t.BASE / "run_01/split.csv"))
        self.assertEqual(len({r["counts_sha256"] for r in self.meta}), 6000)
        self.assertEqual(Counter(r["split"] for r in self.meta),
                         {"train":3600, "validation":1200, "test":1200})
        for key in ("source_session", "dark_sha256", "session"):
            splits = {}
            for r in self.meta:
                self.assertEqual(splits.setdefault(r[key],r["split"]),r["split"])
        for r in self.held:
            self.assertEqual(r["split"], "test")

    def test_no_test_or_validation_water_in_gate(self):
        train = [p.name for p in self.water[1:4]]
        gate = self.models[0]["water_qc"]
        self.assertEqual([g["session"] for g in gate["folds"]], train)
        features = np.concatenate([t.preprocess(p)[1] for p in self.water[1:4]])
        regenerated = qc.fit_blank(features, np.full(1200,qc.BLANK), np.repeat(train,400))
        self.assertEqual(gate,regenerated)
        self.assertEqual(self.models[0]["scaler"].n_samples_seen_,3600)

    def test_legacy_and_new_decisions_are_separate(self):
        previous = table(t.BASE / "run_01/predictions.csv")
        self.assertEqual(len(previous),len(self.held))
        for r,p in zip(self.held,previous,strict=True):
            for key in ("session","point","counts_sha256",*qc.MODELS):
                self.assertEqual(r[key],p[key])
            self.assertEqual(r["old_screening"],p["screening"])
            for m in qc.MODELS:
                self.assertEqual(r[m+"_screened"],r[m] if r["screening"]=="PASS" else "REVIEW")

    def test_holdout_replay_and_batch_invariance(self):
        rows = [r for r in self.held if r["session"] == self.water[0].name]
        self.assertEqual(len(rows),400)
        for idx in (np.arange(400)[::-1],np.array([0]),np.array([387,7,55,134,215])):
            pred,audit = t.predict(*self.models,self.x[idx],self.obs[idx])
            for i,j in enumerate(idx):
                self.assertEqual(audit[i]["screening"],rows[j]["screening"])
                for m in qc.MODELS:
                    self.assertEqual(qc.LABELS[pred[m][i]],rows[j][m])

    def test_instrument_checks(self):
        self.assertIsNone(v2.correct([65535]*2048,[10]*2048)[0])
        self.assertIsNone(v2.correct([250]*2048,[250]*2048)[0])

    def test_safeguards(self):
        # Challenge decision logic only. These perturbations are not unknown sample data.
        ob = np.repeat(self.obs[:1],5,axis=0)
        ob[0,4] = 0.
        ob[1,3] = 1.e5
        ob[2,1] = 0.
        pred = {n:np.full(5,qc.BLANK) for n in qc.MODELS}
        pred["cnn"][3] = 1
        for p in pred.values():
            p[4] = 0
        cases = qc.screen(self.x[:5],ob,self.models[0],pred,np.full(5,1.e4))
        for r,msg in zip(cases,("no broad signal","spike_contrast","roughness",
                               "model disagreement","high PCA"),strict=True):
            self.assertIn(msg,r["screening"])

    def test_refit_is_separate(self):
        final = t.restore(OUT / "refit")[0]
        self.assertEqual(final["scaler"].n_samples_seen_,6000)
        self.assertEqual(len(final["water_qc"]["folds"]),5)
        self.assertEqual(len(table(OUT/"training_replay.csv")),6000)
        self.assertEqual(len(table(OUT/"validation.csv")),1200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
