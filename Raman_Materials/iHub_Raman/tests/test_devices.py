"""Public checkout defaults and local instrument configuration, without USB."""
import json
from pathlib import Path
import tempfile
import unittest

from raman.devices import identities


class DeviceSettingsTests(unittest.TestCase):
    def setUp(self):
        self.file = Path(self.enterContext(tempfile.TemporaryDirectory())) / "devices.local.json"

    def test_without_site_data(self):
        sensor, axes = identities(self.file)
        self.assertEqual(sensor, "UNCONFIGURED")
        self.assertTrue(all(not value.isdecimal() for value in axes.values()))

    def test_explicit_order(self):
        axes = {"Y": "27000002", "Z": "27000003", "X": "27000001"}
        self.file.write_text(json.dumps(dict(spectrometer="TEST0001", axes=axes)))
        sensor, loaded = identities(self.file)
        self.assertEqual((sensor, loaded), ("TEST0001", axes))
        self.assertEqual(list(loaded), list("XYZ"))

    def test_reject_incomplete_duplicate_or_invalid(self):
        for sensor, motors in [("", {}), ("TEST0001", {"X": "27000001"}),
                               ("TEST0001", dict.fromkeys("XYZ", "27000001")),
                               ("TEST0001", dict(X="27000001", Y="27000002", Z="other"))]:
            self.file.write_text(json.dumps(dict(spectrometer=sensor, axes=motors)))
            with self.assertRaises(ValueError):
                identities(self.file)
