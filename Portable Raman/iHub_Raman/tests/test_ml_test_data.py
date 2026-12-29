"""Analysis-only folders, including the old two-list iHub browser contract."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from raman import ml_picker, ml_pure as pure
from raman.ml_flow import Workflow, define_inputs, analyze_scans
from raman.ihub import DataRequest


class TestDataSelection(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.base / "sessions"
        self.root.mkdir()
        self.test = self.base / "Test_Data"

    def grid(self, parent, name):
        folder = parent / name
        folder.mkdir(parents=True)
        (folder / "dark.json").write_text("{}")
        (folder / "completion.json").write_text(json.dumps(dict(
            status="COMPLETED", simulated=False, session_id=name, laser="HIGH",
            plan={"integration_ms": 300}, calibration={"offset": 6.213})))
        return folder

    def test_browser_fingerprints_and_typed_ids_use_same_sources(self):
        for label in pure.LABELS:
            scan = self.grid(self.test / label, label + "_test")
            self.assertEqual(pure.select(self.root, scan.name), scan)
            listing = ml_picker.catalog(self.root)
            self.assertIn(scan.name, listing["sessions"])
            self.assertIn(scan.name, listing["test_data"])
            self.assertNotIn(scan.name, listing["database"])
            digest = hashlib.sha256((scan / "completion.json").read_bytes()).hexdigest()
            self.assertEqual(listing["completion_sha256"][scan.name], digest)
        raw = self.grid(self.root, "Fresh")
        db = self.grid(self.base / "Data_Base" / "R6G", "Training")
        listing = ml_picker.catalog(self.root)
        self.assertNotIn(raw.name, listing["test_data"])
        self.assertEqual(listing["database"], [db.name])
        self.assertEqual(define_inputs(self.root, DataRequest(
            session_id="DI_Water_test", session_id_2=raw.name, session_id_3=db.name)),
            (("DI_Water_test", ""), (raw.name, ""), (db.name, "")))

    def test_ambiguous_unfinished_unlisted_and_linked_folders(self):
        folder = self.grid(self.test / "DI_Water", "duplicate")
        self.grid(self.root, folder.name)
        other = self.grid(self.test / "R6G", "partial")
        (other / "incomplete.json").write_text("{}")
        self.grid(self.test / "Other", "elsewhere")
        self.assertFalse(ml_picker.catalog(self.root)["completion_sha256"])
        for name in ("duplicate", "elsewhere", "../Test_Data", "DI_Water/duplicate"):
            with self.assertRaises(ValueError):
                pure.select(self.root, name)
        self.grid(self.test / "Methylene_Blue", "MB_scan")
        for linked in (self.test, self.test / "Methylene_Blue", self.test / "Methylene_Blue" / "MB_scan"):
            with patch.object(pure, "_link", side_effect=lambda path: path == linked):
                with self.assertRaises(ValueError):
                    pure.select(self.root, "MB_scan")

    def test_training_remains_frozen_and_review_uses_both_branches(self):
        folder = self.grid(self.test / "DI_Water", "Water_test")
        trainer = Mock()
        workflow = Workflow(self.root, trainer)
        key = workflow.inputs(DataRequest(session_id=folder.name, truth="DI Water"))["data_id"]
        with self.assertRaisesRegex(ValueError, "15 frozen"):
            workflow.train(key, "Retrain")
        data = workflow.train(key, "Review")
        pairs = workflow._lookup(data["data_id"])[0]
        self.assertEqual(pairs, ((folder.name, "DI_Water"),))
        trainer.run_all.assert_not_called()
        frames = dict(calibrated=True, calibration_offset=0, points=[[1]], dark=[0], shift_cm_1=[330],
                      metadata=[dict(power="HIGH", integration_ms=300, xy_index=1, position_mm={})])
        from raman.ml_control_release import VERSION
        results = [dict(version=pure.VERSION, rows=[dict(reason="", labels={"cnn":"DI_Water"})]),
                   dict(version=VERSION, rows=[dict(reason="", label="DI_Water")])]
        with patch.object(pure.ml, "read_frames", return_value=frames) as reader, \
                patch.object(pure.ml, "_run_worker", side_effect=results):
            for baseline, model in [(False, "cnn"), (True, "deepcnn")]:
                out = analyze_scans(self.root, pairs, baseline, model, model)
                reader.assert_called_with(folder.parent, folder.name, v2=True)
                self.assertIn("Test_Data | Water_test", out)
                self.assertIn("1/1", out)

    def test_test_folder_cannot_supply_missing_training_grid(self):
        for i, name in enumerate(pure.TRAINING_GRIDS):
            self.grid((self.test if i == 0 else self.base / "Data_Base") / pure.LABELS[i % 3], name)
        with self.assertRaisesRegex(ValueError, "Check Data_Base"):
            define_inputs(self.root, DataRequest())
