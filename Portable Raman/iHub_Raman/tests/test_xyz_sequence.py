"""Home XYZ tests with an in-memory Kinesis queue and a fake clock. No USB."""
from collections import deque
import unittest
from unittest.mock import Mock, call, patch

from raman import manual, motion
from tests import test_motion
from tests.test_kdc_qt_compat import CONFIG


X, Y, Z = (test_motion.TEST_SERIALS[a].encode() for a in "XYZ")


class SequentialHomeTests(unittest.TestCase):
    def setUp(self):
        test_motion.MotionTests.setUp(self)  # patches _load and time before any Kinesis use
        self.config = {a: CONFIG.copy() for a in "XYZ"}
        self.settings = self.enterContext(patch.object(
            motion, "read_configuration", side_effect=lambda *_: self.config.copy()))
        self.event.wait.side_effect = self.wait
        self.queue = {s: deque() for s in self.bits}
        for index, serial in enumerate(self.bits, 1):
            self.bits[serial] = 0x90300104
            self.counts[serial] = index * 1000
        self.dll.CC_GetStageAxisMinPos.return_value = motion.UNSET_STAGE_LIMITS[0]
        self.dll.CC_GetStageAxisMaxPos.return_value = motion.UNSET_STAGE_LIMITS[1]
        self.dll.CC_CanHome.return_value = True
        self.dll.CC_Home.side_effect = self.arrive
        self.dll.CC_StopImmediate.side_effect = self.stop
        self.dll.CC_MessageQueueSize.side_effect = lambda serial: len(self.queue[serial])
        self.dll.CC_GetNextMessage.side_effect = self.message_from_queue
        self.stage = self.enterContext(motion.Kinesis("mock", cancel=self.event, timeout=90))
        self.plan = manual.prepare("XYZ", "home", self.stage.status())
        self.verify_off = Mock()

    def wait(self, seconds):
        self.clock += seconds
        return False

    def message_from_queue(self, serial, mt, mi, data):
        mt._obj.value, mi._obj.value = self.queue[serial].popleft()
        return True

    def arrive(self, serial):
        self.counts[serial] = 0
        self.bits[serial] = 0x90300504
        self.queue[serial].append((2, 0))
        return 0

    def stop(self, serial):
        self.bits[serial] &= ~0x2F0
        return 0

    def run_group(self, **kwargs):
        return self.stage.home_xyz(self.plan, self.verify_off, **kwargs)

    def test_order_and_two_settled_readings_before_next_home(self):
        events = []
        started = []
        updates = []

        def home(serial):
            events.append(serial)
            started.append(self.clock)
            return self.arrive(serial)

        self.dll.CC_Home.side_effect = home
        self.verify_off.side_effect = lambda: events.append("off")
        self.assertIn("X → Y → Z", self.plan.confirmation())
        notice = self.plan.confirmation().casefold()
        self.assertIn("full travel beyond manual limits", notice)
        self.assertIn("verify laser off", notice)
        with patch.object(self.stage, "home", wraps=self.stage.home) as single:
            rows = self.run_group(on_axis=events.append, progress=updates.append)
        self.assertEqual([c.args[0] for c in single.call_args_list], list("XYZ"))
        self.assertEqual(events, ["X", "off", X, "off", "Y", "off", Y, "off", "Z", "off", Z, "off"])
        self.assertEqual([r["homed"] for r in rows.values()], [True] * 3)
        self.assertEqual(updates[-1], rows)
        self.assertEqual([sum(r["homed"] for r in u.values()) for u in updates], [1, 2, 3, 3])
        self.assertTrue(all(b - a >= .7 for a, b in zip(started, started[1:])))
        self.dll.CC_StopImmediate.assert_not_called()
        self.dll.CC_MoveToPosition.assert_not_called()
        self.dll.CC_SetLimitSwitchParams.assert_not_called()

    def test_limit_or_unreviewed_position_blocks_all_starts(self):
        for bit in (1, 2, 3, 8, 0x200):
            self.bits[Y] = 0x90300104 | bit
            with self.subTest(bit=bit), self.assertRaises(ValueError):
                self.run_group()
        self.bits[Y] = 0x90300104
        self.counts[Z] += 6
        with self.assertRaises(ValueError):
            self.run_group()
        self.dll.CC_Home.assert_not_called()

    def test_all_axes_must_support_home_before_x_starts(self):
        self.dll.CC_CanHome.side_effect = lambda serial: serial != Z
        with self.assertRaisesRegex(motion.MotionError, "Z does not support"):
            self.run_group()
        self.dll.CC_Home.assert_not_called()

    def test_laser_off_verification_failure_blocks_next_axis(self):
        self.verify_off.side_effect = [None, None, RuntimeError("OFF check failed")]
        with self.assertRaisesRegex(RuntimeError, "OFF check failed"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)

    def test_cancellation_before_next_axis(self):
        def cancel(axis):
            if axis == "Y":
                self.event.wait.side_effect = None
                self.event.wait.return_value = True
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.run_group(on_axis=cancel)
        self.dll.CC_Home.assert_called_once_with(X)

    def test_cancellation_while_y_seeks_stops_attempted_axes_before_z(self):
        def seek(serial):
            if serial == X:
                return self.arrive(serial)
            self.bits[serial] |= 0x200
            self.event.wait.side_effect = None
            self.event.wait.return_value = True
            return 0
        self.dll.CC_Home.side_effect = seek
        with self.assertRaisesRegex(motion.MotionError, "canceled"):
            self.run_group()
        self.assertEqual(self.dll.CC_Home.call_args_list, [call(X), call(Y)])
        self.assertEqual(self.dll.CC_StopImmediate.call_args_list, [call(Y), call(X)])
        self.assertFalse(any(row["moving"] for row in self.stage.status().values()))

    def test_failure_to_confirm_stop_is_reported(self):
        def seek(serial):
            self.bits[serial] |= 0x202
            return 0
        self.dll.CC_Home.side_effect = seek
        self.dll.CC_StopImmediate.side_effect = lambda serial: 4
        with self.assertRaisesRegex(motion.MotionError, "Check hardware immediately.*X stop not confirmed"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_single_axis_failure_stops_attempted_axes_only_and_never_retries(self):
        self.dll.CC_Home.side_effect = lambda s: 4 if s == Y else self.arrive(s)
        with self.assertRaisesRegex(motion.MotionError, "Y CC_Home failed"):
            self.run_group()
        with self.assertRaisesRegex(motion.MotionError, "idle manual session"):
            self.run_group()
        self.assertEqual(self.dll.CC_Home.call_args_list, [call(X), call(Y)])
        self.assertEqual(self.dll.CC_StopImmediate.call_args_list, [call(Y), call(X)])

    def test_limit_on_idle_peer_during_seek_stops_active_command(self):
        def seek(serial):
            self.bits[serial] |= 0x200
            self.bits[Y] |= 1
            return 0
        self.dll.CC_Home.side_effect = seek
        with self.assertRaisesRegex(motion.MotionError, "hardware limit switch is active on Y"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_reference_contact_during_seek_releases_before_completion(self):
        def seek(serial):
            self.bits[serial] |= 0x201
            return 0

        def progress(rows):
            for axis, row in rows.items():
                if row["status_bits"] & 0x200:
                    self.arrive(motion.SERIALS[axis].encode())

        self.dll.CC_Home.side_effect = seek
        rows = self.run_group(progress=progress)
        self.assertEqual(self.dll.CC_Home.call_args_list, [call(X), call(Y), call(Z)])
        self.assertEqual(motion.active_limits(rows), [])
        self.dll.CC_StopImmediate.assert_not_called()

    def test_wrong_switch_during_seek_stops_active_axis(self):
        def seek(serial):
            self.bits[serial] |= 0x202
            return 0
        self.dll.CC_Home.side_effect = seek
        with self.assertRaisesRegex(motion.MotionError, "Unexpected X limit contact"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_no_homed_event_stops_at_overall_deadline(self):
        def seek(serial):
            self.bits[serial] |= 0x201
            return 0
        self.dll.CC_Home.side_effect = seek
        started = self.clock
        with self.assertRaisesRegex(motion.MotionError, "timed out"):
            self.run_group()
        self.assertGreaterEqual(self.clock - started, self.stage.timeout)
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_stale_during_seek_cannot_pass_as_success(self):
        def seek(serial):
            self.bits[serial] |= 0x200
            self.age = 2 * motion.POLL_MS
            return 0
        self.dll.CC_Home.side_effect = seek
        with self.assertRaisesRegex(motion.MotionError, "Check X feedback.*stop not confirmed"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_ambiguous_soft_limits_during_seek_stop_immediately(self):
        def seek(serial):
            self.bits[serial] |= 0x20C
            return 0
        self.dll.CC_Home.side_effect = seek
        with self.assertRaisesRegex(motion.MotionError, "Check X feedback"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_settling_contact_cannot_start_next_axis(self):
        def stuck(serial):
            self.arrive(serial)
            self.bits[serial] |= 1
            return 0
        self.dll.CC_Home.side_effect = stuck
        with self.assertRaisesRegex(motion.MotionError, "Unexpected X limit contact"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)
        self.dll.CC_StopImmediate.assert_called_once_with(X)

    def test_finished_axis_may_not_drift_between_commands(self):
        def drift(axis):
            if axis == "Y":
                self.counts[X] += 6
        with self.assertRaisesRegex(motion.MotionError, "Home XYZ blocked on X") as caught:
            self.run_group(on_axis=drift)
        self.assertIn("Expected 0 counts", str(caught.exception))
        self.assertIn("Read 6 counts", str(caught.exception))
        self.dll.CC_Home.assert_called_once_with(X)

    def test_pending_axis_may_not_move_between_command_reviews(self):
        def drift(axis):
            if axis == "Y":
                self.counts[Z] -= 6
        expected = self.counts[Z]
        with self.assertRaisesRegex(motion.MotionError, "Home XYZ blocked on Z") as caught:
            self.run_group(on_axis=drift)
        self.assertIn(f"Expected {expected} counts", str(caught.exception))
        self.assertIn(f"Read {expected - 6} counts", str(caught.exception))
        self.dll.CC_Home.assert_called_once_with(X)

    def test_late_stop_from_finished_axis_aborts_sequence(self):
        def late_stop(axis):
            if axis == "Y":
                self.queue[X].append((2, 2))
        with self.assertRaisesRegex(motion.MotionError, "Unexpected motor message"):
            self.run_group(on_axis=late_stop)
        self.dll.CC_Home.assert_called_once_with(X)

    def test_changed_profile_cannot_start_next_axis(self):
        self.settings.side_effect = lambda *_: dict(self.config, Y=dict(CONFIG, home_switch=4))
        with self.assertRaisesRegex(motion.MotionError, "Y settings changed"):
            self.run_group()
        self.dll.CC_Home.assert_called_once_with(X)

    def test_partial_limit_cache_reopens_without_a_second_home(self):
        def partial(serial):
            if serial == X:
                self.queue[serial].append((2, 3))
                self.dll.CC_GetStageAxisMinPos.side_effect = lambda s: (
                    motion.Z_REFERENCE_BOUNDS[0] if s == X and not self.dll.CC_Close.called
                    else motion.UNSET_STAGE_LIMITS[0])
            return self.arrive(serial)
        self.dll.CC_Home.side_effect = partial
        rows = self.run_group()
        self.assertTrue(all(row["homed"] for row in rows.values()))
        self.assertEqual(self.dll.CC_Home.call_args_list, [call(X), call(Y), call(Z)])
        self.assertEqual(self.dll.CC_Open.call_count, 6)
        self.dll.CC_StopImmediate.assert_not_called()

    def test_deadline_not_reset_between_axes(self):
        def delay(axis):
            if axis == "Y":
                self.clock += 91
        with self.assertRaisesRegex(motion.MotionError, "Home XYZ timed out"):
            self.run_group(on_axis=delay)
        self.dll.CC_Home.assert_called_once_with(X)
