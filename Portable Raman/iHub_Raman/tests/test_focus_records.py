"""Optional regression checks on unmodified detector records from this station."""
import csv
import json
import os
import shutil
import tempfile
from pathlib import Path
import unittest

from raman import focus
from raman.focus_light import (export_recovered_focus, off_history, off_summary, retry_readback_only, saved_repeat_notice,
                               verified_low_interval, verified_interval)
from raman.spectrometer import Power
from raman.motion import COUNTS_PER_MM, POSITION_TOLERANCE, _inside_host_limits, _valid_home_start_z
from raman.zero_focus import ZeroPlan, select_repeat
from raman.workflow import AXIS, focus_trace_row


class RecordedSpectra(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ.get("RAMAN_RECORDS", Path(__file__).resolve().parents[2]/"sessions"))

    def library(self, name):
        dark_file = self.base / f"dark_{name}.txt"
        database = self.base / f"Database_{name}.txt"
        if not dark_file.is_file() or not database.is_file():
            self.skipTest("Local reference files unavailable.")
        rows = [line.split() for line in dark_file.read_text().splitlines()[4:] if line.strip()]
        self.assertEqual([float(r[1]) for r in rows], AXIS)
        dark = [int(r[2]) for r in rows]
        results = []
        for line in database.read_text().splitlines():
            pixels = line.partition("Image Data ")[2].split()
            if len(pixels) != len(AXIS):
                continue
            raw = [int(p, 16) for p in pixels]
            if max(raw) < 65535:
                results.append(focus.measure(AXIS, raw, dark))
        return results

    def test_measured_bands(self):
        a, b = self.library("r6g"), self.library("mythylene_blue")
        for records in (a, b):
            self.assertGreater(len(records), 100)
            for spectrum in records:
                self.assertTrue(spectrum.detected)
                self.assertTrue(0 < spectrum.score < 100)
                self.assertGreater(spectrum.area, 0)
                json.dumps(spectrum.summary(), allow_nan=False)
        # Spectral agreement only. The old library has no verified Z positions.
        self.assertGreater(focus.similarity(a[0], a[1]), focus.similarity(a[0], b[0]))
        self.assertFalse(focus.confirmation(a[0], a[1], b[0])["confirmed"])

    def test_recorded_high_reset_and_preset_binding(self):
        # Hardware records only. A manual stream can validate the shared OFF
        # sequence, but cannot establish that a High focus search succeeded.
        path = self.base / "laser_checks" / os.environ.get("RAMAN_HIGH_STREAM_RECORD", "high_stream") / "readback.json"
        if not path.is_file():
            self.skipTest("Local High stream record unavailable.")
        record = json.loads(path.read_bytes())
        self.assertIs(record["simulated"], False)
        self.assertEqual(record["power"], "HIGH")
        steps, count = record["laser_steps"], record["detector_frames"]
        for power in Power:
            self.assertEqual(verified_interval(steps, power, count), power is Power.HIGH)
        self.assertFalse(verified_interval(steps[:-1], Power.HIGH, count))

    def test_recorded_stream_and_individual_low_shots(self):
        """Use original device records only. Neither file is evidence of optical output."""
        stream = self.base / "laser_checks" / os.environ.get("RAMAN_STREAM_RECORD", "low_stream") / "readback.json"
        search = self.base / os.environ.get("RAMAN_SHOTS_RECORD", "interrupted_shots")
        if not stream.is_file() or not search.is_dir():
            self.skipTest("Local Low stream or interrupted search unavailable.")
        low = json.loads(stream.read_bytes())
        self.assertIs(low["simulated"], False)
        self.assertEqual((low["power"], low["detector_frames"]), ("LOW", 32))
        self.assertTrue(verified_low_interval(low["laser_steps"], low["detector_frames"]))
        dark = json.loads((search / "dark.json").read_bytes())
        self.assertIs(dark["simulated"], False)
        shots = sorted(search.glob("focus_*.json"))
        self.assertEqual(len(shots), 47)
        for path in shots:
            frame = json.loads(path.read_bytes())
            self.assertIs(frame["simulated"], False)
            self.assertFalse(verified_low_interval(frame["laser_steps"]))
            observed = focus.measure(AXIS, frame["counts"], dark["counts"])
            self.assertEqual(observed.detected, frame["focus_metrics"]["detected"])
            self.assertAlmostEqual(observed.score, frame["score"])

    def test_negative_z_reading_is_only_for_pre_home_review(self):
        z = -6  # Station USB readback before Auto Focus on 2026-12-23.
        bounds = (0., 2.5)
        self.assertTrue(_inside_host_limits("Z", z, bounds, reviewed_z=z))
        self.assertFalse(_inside_host_limits("Z", z, bounds, reviewed_z=z+1))
        self.assertFalse(_inside_host_limits("Z", z, bounds))
        self.assertFalse(_inside_host_limits("X", z, bounds, reviewed_z=z))
        self.assertFalse(_valid_home_start_z(-POSITION_TOLERANCE - 1))

    def test_pre_home_z_is_independent_of_search_stop(self):
        recovery = self.base / "laser_checks/recovery" / os.environ.get("RAMAN_RECOVERY_RECORD", "verified_recovery")
        search = self.base / os.environ.get("RAMAN_STOP_RECORD", "upper_stop")
        if not recovery.is_dir() or not search.is_dir():
            self.skipTest("Recorded Z readings unavailable.")
        run = json.loads((search / "incomplete.json").read_bytes())
        self.assertIs(run["simulated"], False)
        z = json.loads((recovery / "verification.json").read_bytes())["counts"]["Z"]
        earlier = run["home_z"]["before"]["counts"]["Z"]
        self.assertEqual(z, 103665)
        self.assertTrue(_valid_home_start_z(z))
        self.assertEqual(f"{z / COUNTS_PER_MM:.5f}", "3.00000")
        for stop in (3.0, 2.5, 2.0):
            with self.subTest(stop=stop):
                p = run["plan"]
                plan = ZeroPlan(p["origin"], stop, p["step"], p["start"]).validate()
                bounds = (0., plan.maximum)
                self.assertTrue(_inside_host_limits("Z", z, bounds, reviewed_z=z))
                self.assertFalse(_inside_host_limits("Z", z, bounds, reviewed_z=earlier))
                self.assertFalse(_inside_host_limits("X", z, bounds, reviewed_z=z))
                self.assertFalse(_inside_host_limits("Z", z, bounds))
                self.assertTrue(_inside_host_limits("Z", run["home_z"]["after_counts"]["Z"], bounds))
                self.assertLessEqual(max(plan.coarse_counts()) + POSITION_TOLERANCE, plan.last_count)
                self.assertLessEqual(plan.last_count / COUNTS_PER_MM, stop)

    def test_recorded_upper_stop_and_off_retry(self):
        search = self.base / os.environ.get("RAMAN_STOP_RECORD", "upper_stop")
        if not search.is_dir():
            self.skipTest("Interrupted continuous Low scan unavailable.")
        run = json.loads((search / "incomplete.json").read_bytes())
        self.assertIs(run["simulated"], False)
        plan = ZeroPlan(**{k:run["plan"][k] for k in ("origin", "maximum", "start", "step")}).validate()
        targets = plan.coarse_counts()
        files = sorted(search.glob("focus_*.json"))
        self.assertEqual((len(files), len(targets)), (73, 74))
        self.assertTrue(all(a < b for a,b in zip(targets, targets[1:])))
        self.assertEqual(plan.last_count, 103664)
        self.assertEqual(targets[-1] + POSITION_TOLERANCE, plan.last_count)
        self.assertLessEqual((targets[-1] + POSITION_TOLERANCE) / COUNTS_PER_MM, plan.maximum)
        self.assertEqual(targets[-1] / COUNTS_PER_MM, plan.last_target_mm)
        frames = [json.loads(p.read_bytes()) for p in files]
        self.assertTrue(all(f["simulated"] is False and f["phase"] == "coarse" for f in frames))
        errors = [round(f["position_mm"]["Z"] * COUNTS_PER_MM) - target
                  for f,target in zip(frames,targets[:-1],strict=True)]
        self.assertEqual((errors.count(0),errors.count(1),errors.count(2)), (1,60,12))
        self.assertGreater((plan.last_count + min(e for e in errors if e > 0)) / COUNTS_PER_MM, plan.maximum)
        self.assertLessEqual((targets[-1] + max(errors)) / COUNTS_PER_MM, plan.maximum)
        steps = run["laser_steps"]
        self.assertFalse(verified_low_interval(steps,len(files)))
        history = off_history(steps)
        self.assertEqual(history[0]["readings"], [dict(delay_ms=16, value="1")])
        self.assertEqual([r["value"] for r in history[1]["readings"]], ["0"] * 3)
        self.assertIn("3 SDK OFF readings", off_summary(steps))
        self.assertFalse(retry_readback_only(steps, run["illumination"]))  # Missing stream diagnosis.

    def test_recorded_fine_neighbors_need_a_repeat(self):
        folder = self.base / os.environ.get("RAMAN_NEIGHBORS_RECORD", "fine_neighbors")
        if not folder.is_dir():
            self.skipTest("Fine scan unavailable.")
        run = json.loads((folder / "incomplete.json").read_bytes())
        dark = json.loads((folder / "dark.json").read_bytes())
        self.assertIs(run["simulated"], False)
        self.assertIs(dark["simulated"], False)
        coarse, fine = [], []
        for file in sorted(folder.glob("focus_*.json")):
            row = json.loads(file.read_bytes())
            self.assertIs(row["simulated"], False)
            spectrum = focus.measure(AXIS, row["counts"], dark["counts"])
            self.assertAlmostEqual(spectrum.score, row["score"])
            group = {"coarse": coarse, "fine": fine}[row["phase"]]
            group.append((row["position_mm"]["Z"], spectrum))
        self.assertEqual((len(coarse), len(fine), run["repeat_saved"]), (74, 11, 0))
        coarse_peak = coarse[focus.choose(coarse, coarse=True)][1]
        with self.assertRaises(focus.FocusUnconfirmed):
            focus.choose(fine, coarse=False)  # Grid and line scans retain the original gate.
        i, evidence = focus.autofocus_candidate(fine)
        self.assertEqual((i, evidence["rule"]), (8, "neighbors"))
        self.assertAlmostEqual(fine[i][0], 2.030707, places=6)
        self.assertGreaterEqual(min(evidence["neighbor_similarity"]), .70)
        self.assertGreaterEqual(min(evidence["neighbor_height_ratio"]), .50)
        focus.check_refinement(coarse_peak, fine[i][1])
        self.assertNotIn("confirmed", evidence)
        # This run contains no independent repeat. Never reuse a neighbor as one.
        self.assertFalse((folder / "point_0001.json").exists())
        self.assertFalse(verified_low_interval(run["laser_steps"], len(coarse) + len(fine)))
        self.assertTrue(retry_readback_only(run["laser_steps"], run["illumination"]))

    def test_recorded_broad_peak_advances_to_repeat(self):
        folder = self.base / os.environ.get("RAMAN_BROAD_RECORD", "broad_peak")
        if not folder.is_dir():
            self.skipTest("Broad fine sweep unavailable.")
        run = json.loads((folder / "incomplete.json").read_bytes())
        dark = json.loads((folder / "dark.json").read_bytes())
        self.assertIs(run["simulated"], False)
        self.assertIs(dark["simulated"], False)
        fine = []
        for file in sorted(folder.glob("focus_*.json")):
            frame = json.loads(file.read_bytes())
            self.assertIs(frame["simulated"], False)
            if frame["phase"] == "fine":
                spectrum = focus.measure(AXIS, frame["counts"], dark["counts"])
                self.assertAlmostEqual(spectrum.score, frame["score"])
                fine.append((frame["position_mm"]["Z"], spectrum))
        self.assertEqual((len(fine), run["repeat_saved"]), (11, 0))
        i, evidence = focus.autofocus_candidate(fine)
        self.assertEqual((i, evidence["rule"]), (3, "neighbors"))
        self.assertAlmostEqual(fine[i][0], 2.030707, places=6)
        self.assertLess(evidence["edge_drop_counts"][0],
                        (fine[i][1].noise**2 + fine[0][1].noise**2)**.5)
        self.assertGreaterEqual(min(evidence["neighbor_similarity"]), .70)
        self.assertGreaterEqual(min(evidence["neighbor_height_ratio"]), .50)
        self.assertEqual(sum(s >= focus.MIN_SNR for s in evidence["neighbor_snr"]), 1)
        self.assertNotIn("confirmed", evidence)
        with self.assertRaises(focus.FocusUnconfirmed):
            focus.choose(fine, coarse=False)

    def test_measured_clean_and_retried_focus_shutdown(self):
        cases = ((os.environ.get("RAMAN_BROAD_RECORD", "broad_peak"), True),
                 (os.environ.get("RAMAN_EDGE_RECORD", "fine_edge"), False))
        for name, clean in cases:
            with self.subTest(session=name):
                path = self.base / name / "incomplete.json"
                if not path.is_file():
                    self.skipTest("Station shutdown records unavailable.")
                run = json.loads(path.read_bytes())
                self.assertIs(run["simulated"], False)
                steps, record = run["laser_steps"], run["illumination"]
                self.assertEqual(verified_low_interval(steps, record["frames"]), clean)
                self.assertEqual(retry_readback_only(steps, record), not clean)
                self.assertEqual(record["off_history"], off_history(steps))
                if clean:
                    # A prefix ending at detector cleanup lacks the final readback.
                    self.assertFalse(verified_low_interval(steps[:-1], record["frames"]))

    def test_old_preset_checks_cannot_replace_the_timed_recheck(self):
        folder = self.base / os.environ.get("RAMAN_EARLY_RECORD", "before_off_recheck")
        if not folder.is_dir():
            self.skipTest("Earlier High Auto Focus record unavailable.")
        record = json.loads((folder / "illumination.json").read_bytes())
        self.assertEqual(record["operation"], "Auto Focus")
        self.assertIs(record["stop_at_final_frame"], True)
        self.assertEqual(record["power"], "HIGH")
        steps = record["laser_steps"]
        self.assertGreater(off_history(steps)[0]["readings"][-1]["delay_ms"], 80)
        self.assertTrue(verified_interval(steps, Power.HIGH, record["frames"]))
        self.assertFalse(verified_interval(steps, Power.HIGH, record["frames"], live=True))

    def test_high_repeat_is_kept_separate_from_shutdown(self):
        folder = self.base / os.environ.get("RAMAN_RETRY_RECORD", "high_final_retry")
        if not folder.is_dir():
            self.skipTest("High shutdown record unavailable.")
        run = json.loads((folder / "incomplete.json").read_bytes())
        repeat = json.loads((folder / "point_0001.json").read_bytes())
        self.assertIs(run["simulated"], False)
        self.assertEqual(run["status"], "FAILED")
        self.assertEqual(run["repeat_evidence"], focus_trace_row("point_0001.json", repeat))
        self.assertIs(repeat["confirmation"]["confirmed"], True)
        self.assertIn(f"Z {repeat['position_mm']['Z']:.5f} mm", saved_repeat_notice(run))
        self.assertIn("Z not parked", saved_repeat_notice(run))
        steps, record = run["laser_steps"], run["illumination"]
        self.assertEqual(record["frames"], 31)
        self.assertTrue(retry_readback_only(steps, record))
        self.assertFalse(verified_interval(steps, Power.HIGH, record["frames"]))
        self.assertIs(record["off_verified"], False)
        self.assertFalse(verified_interval(steps, Power.HIGH, record["frames"], live=True))
        self.assertFalse(retry_readback_only(steps[:-1], record))
        for detail in ("ON at +16 ms", "retry accepted at +39 ms", "3 SDK OFF readings at +55, +75, +96 ms",
                       "2 additional OFF readings during reset"):
            self.assertIn(detail, off_summary(steps))

    def test_verified_recovery_exports_only_review_tables(self):
        folder = self.base / os.environ.get("RAMAN_RETRY_RECORD", "high_final_retry")
        recoveries = (self.base / "laser_checks/recovery").glob("*/previous_session.json")
        marker = next((p for p in recoveries if json.loads(p.read_bytes()).get("session_id") == folder.name), None)
        if not folder.is_dir() or not marker:
            self.skipTest("Matching local shutdown review unavailable.")
        recovery = json.loads(marker.with_name("verification.json").read_bytes())
        self.assertTrue(recovery["local_clearance"])
        self.assertEqual(len(recovery["off_checks"]), 2)
        dark = json.loads((folder / "dark.json").read_bytes())
        point = json.loads((folder / "point_0001.json").read_bytes())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(folder, root / folder.name)
            note = export_recovered_focus(root, marker.read_bytes())
            self.assertIn("No upload", note)
            self.assertFalse((root / folder.name / "completion.json").exists())
            review = root / "_review" / folder.name
            with (review / "z_search.csv").open(encoding="utf-8") as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual(len(rows), 31)
            self.assertEqual(float(rows[-1]["z_mm"]), point["position_mm"]["Z"])
            with (review / "spectra.csv").open(encoding="utf-8") as fp:
                spectrum = list(csv.DictReader(fp))
            self.assertEqual(len(spectrum), 2048)
            self.assertEqual([int(row["dark_subtracted"]) for row in spectrum],
                             [v-d for v,d in zip(point["counts"], dark["counts"])])
            (root / folder.name / "focus_0001.json").unlink()
            with self.assertRaises(FileNotFoundError):
                export_recovered_focus(root, marker.read_bytes())

    def test_measured_fine_edge_with_outer_coarse_neighbor(self):
        folder = self.base / os.environ.get("RAMAN_EDGE_RECORD", "fine_edge")
        if not folder.is_dir():
            self.skipTest("Fine edge record unavailable.")
        run = json.loads((folder / "incomplete.json").read_bytes())
        self.assertIs(run["simulated"], False)
        dark = json.loads((folder / "dark.json").read_bytes())
        self.assertIs(dark["simulated"], False)
        coarse, fine = [], []
        for path in sorted(folder.glob("focus_*.json")):
            frame = json.loads(path.read_bytes())
            self.assertIs(frame["simulated"], False)
            measurement = focus.measure(AXIS, frame["counts"], dark["counts"])
            self.assertAlmostEqual(measurement.score, frame["score"])
            group = {"coarse": coarse, "fine": fine}[frame["phase"]]
            group.append((frame["position_mm"]["Z"], measurement))
        self.assertEqual((len(coarse), len(fine), run["repeat_saved"]), (64, 11, 0))
        with self.assertRaisesRegex(focus.FocusUnconfirmed, "edge"):
            focus.autofocus_candidate(fine)
        center = focus.choose(coarse, coarse=True)
        plan = ZeroPlan(**{k: run["plan"][k] for k in ("origin", "maximum", "start", "step")})
        grid = plan.validate().coarse_counts()
        lo, hi = grid[center-1], grid[center+1]
        targets = [lo + round((hi-lo)*j/10) for j in range(11)]
        index, target, evidence = select_repeat(coarse, center, fine, targets)
        self.assertEqual((index, evidence["rule"], evidence["fine_edge"]), (0, "neighbors", "left"))
        self.assertEqual(evidence["neighbor_z_mm"], [coarse[center-2][0], fine[1][0]])
        self.assertAlmostEqual(fine[index][0], 1.984086, places=6)
        self.assertEqual(target, lo/COUNTS_PER_MM)
        self.assertNotIn("confirmed", evidence)
        self.assertFalse((folder / "point_0001.json").exists())
        # The partial measured bracket alone has no exterior sample.
        with self.assertRaises(focus.FocusUnconfirmed):
            select_repeat(coarse[center-1:center+2], 1, fine, targets)

    def test_unconfirmed_z_record(self):
        folder = self.base / os.environ.get("RAMAN_Z_RECORD", "archived_z_search")
        if not folder.is_dir():
            self.skipTest("Original partial Z sweep unavailable.")
        dark = json.loads((folder/"dark.json").read_text(encoding="utf-8"))
        self.assertIs(dark["simulated"], False)
        self.assertEqual(dark["shift_cm_1"], AXIS)
        observed = []
        for path in sorted(folder.glob("focus_*.json")):
            frame = json.loads(path.read_text(encoding="utf-8"))
            self.assertIs(frame["simulated"], False)
            spectrum = focus.measure(AXIS, frame["counts"], dark["counts"])
            row = focus_trace_row(path.name, dict(frame, focus_mode=focus.MODE,
                                                  focus_metrics=spectrum.summary()))
            self.assertFalse(row["detected"])
            observed.append((row["z_mm"], spectrum))
        self.assertEqual(len(observed), 108)
        with self.assertRaisesRegex(focus.FocusUnconfirmed, "no supported peak"):
            focus.choose(observed, coarse=True)
        with self.assertRaises(focus.FocusUnconfirmed):
            focus.autofocus_candidate(observed)
