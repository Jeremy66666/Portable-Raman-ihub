"""Isolated tests. No browser, USB, registration files or real network client."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from raman import transfer as t

SOURCE = str(uuid.uuid4())
SESSION = "raman_20261221_161900_1234abce"
DEST = "/pcl_photonics/Portable-Raman/" + SESSION


class FakeGlobus:
    """Only the Transfer SDK payload builder is real. All services are fake."""
    def __init__(self, staging):
        self.staging = staging
        self.staged = {}
        self.posts = []
        self.state = "SUCCEEDED"
        self.task = str(uuid.uuid4())
        self.drop_response = False
        self.conflict = False
        self.skipped = False
        self.destination_size_delta = 0
        self.count_delta = 0
        self.rename_remote = False

    def operation_stat(self, collection, path):
        if ((collection == SOURCE and path.rstrip("/") == t._mapped(self.staging))
                or (collection == t.ARC and path.rstrip("/") == t.DESTINATION.rstrip("/"))):
            data = {"type": "dir"}
        elif collection == t.ARC and path.rstrip("/") == DEST:
            exists = self.conflict or (self.posts and self.state == "SUCCEEDED")
            data = {"type": "dir"} if exists else None
        else:
            raise AssertionError(f"Unexpected stat for {collection} {path}")
        return SimpleNamespace(data=data)

    def operation_ls(self, collection, path, **kwargs):
        if collection != t.ARC or path.rstrip("/") != DEST or self.state != "SUCCEEDED":
            raise AssertionError(f"Unexpected directory listing for {collection} {path}")
        entries = []
        for item in self.posts[-1]["DATA"]:
            name = item["destination_path"].rsplit("/", 1)[-1]
            payload = self.staged[item["source_path"]]
            entries.append(dict(name=name, type="file", size=len(payload) + self.destination_size_delta))
        if self.rename_remote:
            entries[0]["name"] = "unexpected.json"
        return SimpleNamespace(data={"DATA": entries})

    def get_submission_id(self):
        return {"value": str(uuid.uuid4())}

    def submit_transfer(self, data):
        self.staged = {t._mapped(path): path.read_bytes() for path in self.staging.iterdir()}
        self.posts.append(data)
        if self.drop_response:
            self.drop_response = False
            raise OSError("confidential network details")
        return {"task_id": self.task}

    def get_task(self, task_id):
        return dict(status=self.state, label=SESSION, task_id=self.task,
                    source_endpoint_id=SOURCE, destination_endpoint_id=t.ARC,
                    files_transferred=len(self.posts[-1]["DATA"]) - int(self.skipped) + self.count_delta,
                    files_skipped=int(self.skipped),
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
                     patch.object(t, "_settings", return_value=(SOURCE, "sha256:"+"a"*64)),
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

    def test_folder_payload_and_duplicate(self):
        updates = []
        row = t.upload(self.folder, timeout=0, progress=updates.append)
        self.assertIn(row["task_id"], "\n".join(updates))
        self.assertEqual("SUCCEEDED", row["status"])
        self.assertEqual(DEST, row["destination"].rstrip("/"))
        data = self.fake.posts[0]
        self.assertEqual(SOURCE, data["source_endpoint"])
        self.assertEqual(t.ARC, data["destination_endpoint"])
        self.assertTrue(data["verify_checksum"])
        self.assertFalse(data["delete_destination_extra"])
        self.assertTrue(data["encrypt_data"])
        self.assertEqual(len(self.files), len(data["DATA"]))
        sources = {name: t._mapped(self.stage / (SESSION + "__" + name)) for name in self.files}
        self.assertEqual({src: (self.folder / name).read_bytes() for name, src in sources.items()},
                         self.fake.staged)
        self.assertEqual({(src, DEST + "/" + name, False) for name, src in sources.items()},
                         {(item["source_path"], item["destination_path"], item["recursive"])
                          for item in data["DATA"]})
        self.assertEqual(row["task_id"], self.upload()["task_id"])
        self.assertEqual(1, len(self.fake.posts))
        t._client.assert_called_once()

    def test_folder_receipt_preserves_previous_zip_transfer(self):
        old = self.folder / "globus_receipt.json"
        legacy = dict(session_id=SESSION, source_collection=SOURCE, destination_collection=t.ARC,
                      source_path=t._mapped(self.stage / (SESSION + ".zip")), destination=DEST + ".zip",
                      status="SUCCEEDED", task_id=str(uuid.uuid4()), submission_id=str(uuid.uuid4()),
                      bytes=100, sha256="a" * 64)
        original = json.dumps(legacy).encode()
        old.write_bytes(original)
        row = self.upload()
        self.assertEqual(original, old.read_bytes())
        self.assertEqual("globus_folder_receipt.json", t.RECEIPT)
        self.assertNotEqual(legacy["task_id"], row["task_id"])
        self.assertEqual(row["task_id"], json.loads((self.folder / t.RECEIPT).read_bytes())["task_id"])
        self.assertNotIn("globus_receipt.json", {item["destination_path"].rsplit("/", 1)[-1]
                                                for item in self.fake.posts[0]["DATA"]})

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
        self.fake.rename_remote = True
        with self.assertRaises(t.TransferError):
            self.upload()
        self.fake.rename_remote = False
        self.fake.count_delta = -1
        with self.assertRaises(t.TransferError):
            self.upload()
        self.fake.count_delta = 0
        self.fake.skipped = True
        with self.assertRaises(t.TransferError):
            self.upload()
        self.assertEqual(1, len(self.fake.posts))


if __name__ == "__main__":
    unittest.main()
