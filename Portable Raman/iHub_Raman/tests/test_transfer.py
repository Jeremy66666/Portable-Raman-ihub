"""Isolated tests. No browser, USB, registration files or real network client."""
import json
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from raman import transfer as t

SOURCE = str(uuid.uuid4())
SESSION = "raman_20261221_161900_1234abce"


class FakeGlobus:
    """Only the Transfer SDK payload builder is real. All services are fake."""
    def __init__(self, staging):
        self.archive = staging / (SESSION + ".zip")
        self.posts = []
        self.state = "SUCCEEDED"
        self.task = str(uuid.uuid4())
        self.drop_response = False
        self.conflict = False
        self.skipped = False
        self.destination_size_delta = 0

    def operation_stat(self, collection, path):
        if not path.endswith(".zip"):
            data = {"type": "dir"}
        elif collection == t.ARC and not (self.conflict or (self.posts and self.state == "SUCCEEDED")):
            data = None
        else:
            delta = self.destination_size_delta if collection == t.ARC else 0
            data = {"type": "file", "size": self.archive.stat().st_size + delta}
        return SimpleNamespace(data=data)

    def get_submission_id(self):
        return {"value": str(uuid.uuid4())}

    def submit_transfer(self, data):
        self.posts.append(data)
        if self.drop_response:
            self.drop_response = False
            raise OSError("confidential network details")
        return {"task_id": self.task}

    def get_task(self, task_id):
        return dict(status=self.state, label=SESSION, task_id=self.task,
                    source_endpoint_id=SOURCE, destination_endpoint_id=t.ARC,
                    files_transferred=int(not self.skipped), files_skipped=int(self.skipped),
                    verify_checksum=True)


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.folder = base / SESSION
        self.folder.mkdir()
        self.marker = dict(status="COMPLETED", simulated=False, session_id=SESSION,
                           point_count=1, focus_count=2)
        self.write_marker()
        self.files = {"spectra.csv", "point_0001.json", "focus_0001.json",
                      "focus_0002.json", "dark.json", "completion.json"}
        for filename in self.files - {"completion.json"}:
            (self.folder / filename).write_text('{"values":[12,34]}', encoding="utf-8")
        (self.folder / "config.json").write_text("PRIVATE", encoding="utf-8")
        self.stage = base / "staging"
        self.stage.mkdir()
        self.fake = FakeGlobus(self.stage)
        for item in (patch.object(t, "STAGING", self.stage),
                     patch.object(t, "_settings", return_value=(SOURCE, str(uuid.uuid4()))),
                     patch.object(t, "_client", return_value=self.fake)):
            item.start()
            self.addCleanup(item.stop)
        try:
            import globus_sdk  # noqa: F401
        except ImportError:
            # The standalone simulator may run in a Python without Bridge10.
            class FakeTransferData(dict):
                def __init__(self, source_endpoint, destination_endpoint, **kwargs):
                    super().__init__(source_endpoint=source_endpoint, destination_endpoint=destination_endpoint,
                                     DATA=[], **kwargs)

                def add_item(self, src, dst, **kwargs):
                    self["DATA"].append(dict(source_path=src, destination_path=dst, **kwargs))
            fake = SimpleNamespace(TransferData=FakeTransferData, __version__="mock")
            sdk = patch.dict("sys.modules", {"globus_sdk": fake})
            sdk.start()
            self.addCleanup(sdk.stop)

    def write_marker(self, **updates):
        content = json.dumps(dict(self.marker, **updates))
        (self.folder / "completion.json").write_text(content, encoding="utf-8")

    def upload(self):
        return t.upload(self.folder, timeout=0)

    def test_read_only_preflight(self):
        self.assertTrue(t.check()["ok"])
        t._client.assert_not_called()
        self.assertTrue(t.login()["ok"])
        self.assertFalse(list(self.stage.iterdir()))
        self.assertFalse(self.fake.posts)

    def test_archive_payload_and_duplicate(self):
        updates = []
        row = t.upload(self.folder, timeout=0, progress=updates.append)
        self.assertIn("Verifying instrument data", updates[0])
        self.assertIn("Connecting to Globus", updates[1])
        self.assertIn(row["task_id"], updates[-1])
        self.assertEqual("SUCCEEDED", row["status"])
        with zipfile.ZipFile(self.fake.archive) as z:
            self.assertEqual(self.files, set(z.namelist()))
            self.assertIsNone(z.testzip())
        data = self.fake.posts[0]
        self.assertEqual(t.ARC, data["destination_endpoint"])
        self.assertTrue(data["verify_checksum"])
        self.assertFalse(data["delete_destination_extra"])
        self.assertTrue(data["encrypt_data"])
        self.assertEqual(1, len(data["DATA"]))
        self.assertFalse(data["DATA"][0]["recursive"])
        self.assertEqual("/pcl_photonics/raman_workflows/" + SESSION + ".zip",
                         data["DATA"][0]["destination_path"])
        self.assertEqual(row["task_id"], self.upload()["task_id"])
        self.assertEqual(1, len(self.fake.posts))
        t._client.assert_called_once()

    def test_bad_session(self):
        for change in ({"status": "STOPPED"}, {"simulated": True}, {"simulated": None},
                       {"session_id": "other"}, {"focus_count": 0}, {"point_count": 2},
                       {"point_count": True}):
            with self.subTest(**change):
                self.write_marker(**change)
                with self.assertRaises(t.TransferError):
                    self.upload()
        self.write_marker()
        (self.folder / "dark.json").unlink()
        with self.assertRaises(t.TransferError):
            self.upload()
        t._client.assert_not_called()
        self.assertFalse(list(self.stage.iterdir()))

    def test_reject_link(self):
        target = self.folder / "point_0001.json"
        lstat = Path.lstat

        def fake_lstat(path):
            info = lstat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_nlink=2) if path == target else info

        with patch.object(Path, "lstat", fake_lstat):
            with self.assertRaises(t.TransferError):
                self.upload()
        t._client.assert_not_called()

    def test_uncertain_submission_uses_original_id_and_omits_exception_text(self):
        self.fake.drop_response = True
        with self.assertRaises(t.TransferError) as caught:
            self.upload()
        self.assertNotIn("confidential", str(caught.exception))
        row = json.loads((self.folder / t.RECEIPT).read_text(encoding="utf-8"))
        self.assertEqual("SUBMITTING", row["status"])
        self.assertEqual("SUCCEEDED", self.upload()["status"])
        self.assertEqual([row["submission_id"]] * 2, [p["submission_id"] for p in self.fake.posts])

    def test_changed_source_blocks_retry(self):
        self.fake.drop_response = True
        with self.assertRaises(t.TransferError):
            self.upload()
        (self.folder / "spectra.csv").write_text("changed", encoding="utf-8")
        with self.assertRaises(t.TransferError):
            self.upload()
        self.assertEqual(1, len(self.fake.posts))

    def test_polling_resumes_original_task(self):
        self.fake.state = "ACTIVE"
        self.assertEqual("ACTIVE", self.upload()["status"])
        self.fake.state = "SUCCEEDED"
        self.assertEqual("SUCCEEDED", self.upload()["status"])
        self.assertEqual(1, len(self.fake.posts))

    def test_failed_is_retryable_only_after_terminal_confirmation(self):
        self.fake.state = "FAILED"
        self.assertEqual("FAILED", self.upload()["status"])
        self.assertEqual("FAILED", self.upload()["status"])
        self.assertNotEqual(self.fake.posts[0]["submission_id"], self.fake.posts[1]["submission_id"])
        self.fake.state = "ACTIVE"
        with self.assertRaises(t.TransferError):
            self.upload()
        self.assertEqual(2, len(self.fake.posts))

    def test_remote_conflict(self):
        self.fake.conflict = True
        with self.assertRaises(t.TransferError):
            self.upload()
        self.assertFalse(self.fake.posts)

    def test_remote_mismatch(self):
        self.fake.destination_size_delta = 1
        with self.assertRaises(t.TransferError):
            self.upload()
        self.fake.destination_size_delta = 0
        self.fake.skipped = True
        with self.assertRaises(t.TransferError):
            self.upload()
        self.assertEqual(1, len(self.fake.posts))


if __name__ == "__main__":
    unittest.main()
