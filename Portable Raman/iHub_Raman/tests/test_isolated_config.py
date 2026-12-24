"""Offline routing checks. Only synthetic credentials and registration IDs."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from raman import ihub, transfer


class IsolatedConfigTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(ihub, "CONFIG", self.root / "ihub.local.json"))
        self.enterContext(patch.object(ihub, "BROKER_ENV", self.root / ".env"))
        self.enterContext(patch.object(transfer, "CONFIG", self.root / "globus.local.json"))
        self.enterContext(patch.object(transfer, "STAGING", self.root))
        self.enterContext(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root),
            "PCL_IHUB_BROKER_PASSWORD": "ignore-this-shared-password",
        }))
        self.broker = dict(host="127.0.0.1", port=5673, protocol="amqp0.9.1",
                           username="portable_raman", is_root=True)
        self.credentials = "BROKER_USERNAME=portable_raman\nBROKER_PASSWORD=local-only\n"
        ihub.BROKER_ENV.write_text(self.credentials, encoding="utf-8")
        self.configure()

    def configure(self, confirmed=True, **overrides):
        ihub.CONFIG.write_text(json.dumps({
            "broker": dict(self.broker, **overrides),
            "operator": {"restricted_broker_access_confirmed": confirmed},
        }), encoding="utf-8")

    def test_only_dedicated_broker(self):
        cfg = ihub.broker()
        self.assertEqual((cfg.host, cfg.port, cfg.username, cfg.password),
                         ("127.0.0.1", 5673, "portable_raman", "local-only"))
        for change in (dict(port=5672), dict(host="0.0.0.0"), dict(protocol="mqtt"),
                       dict(username="shared"), dict(confirmed=False)):
            self.configure(**change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                ihub.broker()

    def test_missing_or_duplicate_credentials_never_fall_back(self):
        for text in ("", self.credentials * 2, "BROKER_USERNAME=portable_raman\n",
                     self.credentials.replace("local-only", " ")):
            ihub.BROKER_ENV.write_text(text, encoding="utf-8")
            with self.assertRaises(RuntimeError):
                ihub.broker()

    def test_globus_route_and_registration_must_match(self):
        source, image = str(uuid.uuid4()), "sha256:" + "a"*64
        registration = self.root / "Globus Connect/client-id.txt"
        registration.parent.mkdir()
        registration.write_text(source, encoding="utf-8")
        route = dict(source_collection=source, destination_collection=transfer.ARC,
                     destination_path=transfer.DESTINATION, pcl_image_id=image)
        transfer.CONFIG.write_text(json.dumps(route), encoding="utf-8")
        self.assertEqual(transfer._settings(), (source, image))
        for change in (dict(destination_path="/other/"), dict(source_collection=str(uuid.uuid4())),
                       dict(destination_collection=str(uuid.uuid4()))):
            transfer.CONFIG.write_text(json.dumps(dict(route, **change)), encoding="utf-8")
            with self.subTest(change=change), self.assertRaises(transfer.TransferError):
                transfer._settings()
