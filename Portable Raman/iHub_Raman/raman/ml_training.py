"""Sequence only the fixed V2.2 protocol. No paths or executable code arrive over iHub."""
import json
from pathlib import Path
import subprocess
import threading
from uuid import uuid4

from .capabilities import TRAINING_STEPS
from .machine_learning import PYTHON

WORKER = Path(__file__).with_name("ml_training_worker.py")


class TrainingRun:
    """Keep spectra and intermediate weights inside one short-lived ML process."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.timer = None
        self.expected = None

    def _finish(self):
        if self.timer:
            self.timer.cancel()
        proc, self.process = self.process, None
        self.timer = self.expected = None
        if proc:
            try:
                proc.stdin.close()
                proc.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait()
            finally:
                proc.stdout.close()

    def _expire(self, token):
        with self.lock:
            if token == self.expected:
                self._finish()

    def run_all(self, mode, *, settings=None):
        """Run the same protocol as the original eight-step Campaign in one node."""
        report = {}
        result = self.advance(TRAINING_STEPS[0], mode=mode, settings=settings)
        for step in TRAINING_STEPS[1:]:
            result = self.advance(step, training_id=result["training_id"], report=report)
        if report.get("mode") != mode or (settings is not None and report.get("config") != settings):
            raise ValueError("Missing V2.2 training report.")
        return result["message"], report

    def advance(self, step, *, mode=None, training_id=None, report=None, settings=None):
        if not self.lock.acquire(blocking=False):
            raise ValueError("Another training step is running.")
        try:
            index = TRAINING_STEPS.index(step)
            if settings is not None and (index or mode != "Retrain"):
                raise ValueError("Custom parameters are only applied when starting Retrain.")
            if not index:
                if mode not in ("Review", "Retrain") or training_id is not None:
                    raise ValueError("Select Review or Retrain.")
                if self.process is not None:
                    raise ValueError("An active pipeline exists. Canceled runs expire after 120 seconds.")
                cmd = [str(PYTHON), "-I", "-B", "-X", "utf8", str(WORKER), mode]
                if settings is not None:
                    cmd.append(json.dumps(settings, allow_nan=False))
                self.process = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            elif self.expected != (step, training_id) or mode is not None:
                raise ValueError("Start at training_data and connect the steps in order.")
            if self.timer:
                self.timer.cancel()
            proc = self.process
            # A canceled chain cannot automatically trigger the following fit.
            timeout = threading.Timer(1200, proc.kill)
            timeout.daemon = True
            timeout.start()
            try:
                proc.stdin.write((step + "\n").encode("ascii"))
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise ValueError(f"{step} worker stopped or timed out. Check the Raman ML environment.")
                reply = json.loads(line)
                if reply.get("step") != step or not reply.get("message"):
                    raise ValueError(reply.get("error", "Invalid V2.2 worker response."))
            except Exception:
                self._finish()
                raise
            finally:
                timeout.cancel()
            token = uuid4().hex
            if index == len(TRAINING_STEPS) - 1:
                self._finish()
                if report is not None:
                    report.update(reply["report"])
            else:
                self.expected = (TRAINING_STEPS[index + 1], token)
                self.timer = threading.Timer(120, self._expire, args=(self.expected,))
                self.timer.daemon = True
                self.timer.start()
            return dict(message=reply["message"], training_id=token)
        except OSError as exc:
            raise ValueError("Check the local V2.2 worker and ML environment.") from exc
        finally:
            self.lock.release()
