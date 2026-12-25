"""Offline. The C# tests compile with a substitute USB SDK and no device DLL."""
import json
import os
import unittest
from unittest.mock import patch

from raman import spectrometer as spec


class CalibrationTest(unittest.TestCase):
    def test_axis(self):
        axis = json.loads(spec._SOURCE.with_name("axis.json").read_text(encoding="ascii"))
        self.assertEqual(len(axis), 2048)
        self.assertEqual((axis[0], axis[-1]), (57.42448267, 3234.590358))
        self.assertTrue(all(x < y for x, y in zip(axis, axis[1:])))

    @unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
    def test_vendor_signatures_without_usb(self):
        dll = spec._SOURCE.parents[1] / "vendor/raman/wrrusb2a.dll"
        if not dll.is_file():
            self.skipTest("Run prepare.py to extract the vendor DLL")
        self.assertIn("wrrusb2a", spec.check_sdk(dll)["sdk"])


_FAKE_HOST = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$source = [IO.File]::ReadAllText($env:RAMAN_BRIDGE_PATH) + $env:TEST_SDK
$source = $source.Replace("PCL_C15471_", "PCL_FakeSdk_$PID")
Add-Type -TypeDefinition $source -ReferencedAssemblies System.dll,System.Web.Extensions.dll
[Hamamatsu]::Run($env:RAMAN_MODE)
"""

# This stub models the actual ref-parameter signatures. Assertions in the stub
# make unexpected light, missed cleanup or stale/wrong buffer reads fail a test.
_FAKE_SDK = r"""
namespace WRRUSB2_DLL {
    public static class Usb2Struct {
        public enum Cusb2Err { ok, waiting, notList, notAccess, notFrame }
        public sealed class CModuleInformation {
            public string product = "TEST\0\0", serial = "0123  ", firmware = "1.0";
        }
        public sealed class CSpectroInformation {
            public string unit = "unit", sensor = "ccd";
        }
        public sealed class CModuleProperty { public int pixel = 2048, resolution = 14; }
    }
    public sealed class WRRUSB2 {
        string test = Environment.GetEnvironmentVariable("TEST_CASE");
        long enabled, power = 3, polls;
        double exposure = 1000000, cycle = 1100000;
        bool allocated, running;
        public long USB2_initialize() { return 0; }
        public long USB2_uninitialize() { return 0; }
        public long USB2_getModuleConnectionList(short[] list, ref ushort number) {
            list[0] = 5; list[1] = 6;
            number = (ushort)(test == "many" ? 2 : 1);
            return 0;
        }
        public long USB2_open(long id) { return test == "probe" || id != 5 ? 3 : 0; }
        public long USB2_close(long id) {
            if (running || allocated || enabled != 0)
                throw new Exception("Missing cleanup");
            return 0;
        }
        public long USB2_getModuleInformation(long id, ref Usb2Struct.CModuleInformation m) { return 0; }
        public long USB2_getSpectroInformation(long id, ref Usb2Struct.CSpectroInformation s) { return 0; }
        public long USB2_getModuleProperty(long id, ref Usb2Struct.CModuleProperty p) { return 0; }
        public long USB2_getLDPowerEnable(long id, ref long x) {
            x = test == "already_on" ? 1 : enabled;
            return 0;
        }
        public long USB2_setLDPowerEnable(long id, long x) {
            if (test == "dark") throw new Exception("Unexpected laser command");
            if (power != 1) throw new Exception("Unsafe laser power");
            enabled = x;
            if (x == 1 && test == "enable_fail") return 3;
            if (x == 0 && test == "off_fail") return 3;
            return 0;
        }
        public long USB2_getLDPower(long id, ref long x) { x = power; return 0; }
        public long USB2_setLDPower(long id, long x) { power = x; return 0; }
        public long USB2_setCaptureMode(long id, long x) { return 0; }
        public long USB2_setTriggerMode(long id, long x) { return 0; }
        public long USB2_setDataCount(long id, long x) { return 0; }
        public long USB2_setDataTransmit(long id, long x) { return 0; }
        public long USB2_getExposureTime(long id, ref double x) { x = exposure; return 0; }
        public long USB2_getExposureCycle(long id, ref double x) { x = cycle; return 0; }
        public long USB2_setExposureTime(long id, double x) {
            exposure = x; return x > cycle ? 3 : 0;
        }
        public long USB2_setExposureCycle(long id, double x) {
            cycle = x; return x < exposure ? 3 : 0;
        }
        public long USB2_setGain(long id, long sensor, long gain) { return gain; }
        public long USB2_getImageSize(long id, ref long x, ref long y) { x=2048; y=1; return 0; }
        public long USB2_allocateBuffer(long id, long n) { allocated = true; return 0; }
        public long USB2_captureStart(long id, long n) {
            if (!allocated || running || exposure != 100000 || cycle != 200000)
                throw new Exception("Invalid capture state");
            running = true;
            polls = 0;
            if (test == "start_fail") return 3;
            return 0;
        }
        public long USB2_getCaptureStatus(long id, ref long count, ref long index) {
            if (test == "wait" || test == "timeout" || polls++ == 0) return 1;
            if (test == "drop") return 4;
            count = 2; index = 0;
            return 0;
        }
        public long USB2_getImageHeaderData(long id, ref ushort[] h, ref ushort[] p,
                                           long index, long n, ref ulong[] t) {
            if (index != 4 || n != 1 || !running) return 3;
            p[0] = (ushort)(enabled == 1 ? 777 : 100);
            if (test == "invalid") p[1] = 16384;
            return 0;
        }
        public long USB2_captureStop(long id) { running = false; return 0; }
        public long USB2_releaseBuffer(long id) { allocated = false; return 0; }
    }
}
"""


@unittest.skipUnless(os.name == "nt", "Windows PowerShell required")
class OfflineCaptureTest(unittest.TestCase):
    def setUp(self):
        host = patch.object(spec, "_HOST", _FAKE_HOST)
        sdk = _FAKE_SDK.replace("count = 2; index = 0;",
                               "count = enabled == 1 ? 1 : 2; index = enabled == 1 ? 4 : 0;")
        environment = patch.dict(os.environ, TEST_SDK=sdk, TEST_CASE=self._testMethodName[5:])
        host.start()
        environment.start()
        self.addCleanup(host.stop)
        self.addCleanup(environment.stop)

    def test_probe(self):
        self.assertEqual(spec.probe(__file__), {"count": 1, "ids": [5]})

    def test_many(self):
        with self.assertRaisesRegex(RuntimeError, "found 2"):
            with spec.Spectrometer(__file__):
                self.fail("Ambiguous identification")

    def test_already_on(self):
        with self.assertRaisesRegex(RuntimeError, "laser may already be on"):
            with spec.Spectrometer(__file__):
                self.fail("Unexpected laser status")

    def test_dark(self):
        with spec.Spectrometer(__file__) as sdk:
            self.assertEqual(sdk.info["model"], "TEST")
            self.assertEqual(sdk.info["serial"], "0123")
            self.assertEqual(sdk.info["saturation"], 16383)
            self.assertEqual(sdk.capture(dark=True)[0], 100)
            with self.assertRaises(ValueError):
                sdk.capture(dark="false")

    def test_shots(self):
        with spec.Spectrometer(__file__) as sdk:
            for dark in (True, False, False, True):
                self.assertEqual(sdk.capture(dark=dark)[0], 100 if dark else 777)
                if not dark:
                    self.assertTrue(spec.clean_scan_off(sdk.last_steps, spec.Power.LOW))
                    self.assertTrue(any("Scan frame 1/1 read" in s for s in sdk.last_steps))
                    self.assertTrue(any("Preset reapplied after ON 1" in s for s in sdk.last_steps))

    def _failure(self, error):
        with spec.Spectrometer(__file__) as sdk:
            with self.assertRaisesRegex(RuntimeError, error):
                sdk.capture(dark=False)
            with self.assertRaisesRegex(RuntimeError, "not connected"):
                sdk.capture(dark=False)

    def test_drop(self):
        self._failure("getCaptureStatus rc=4")

    def test_timeout(self):
        self._failure("No valid frame within 8 seconds")

    def test_start_fail(self):
        self._failure("captureStart rc=3")

    def test_enable_fail(self):
        self._failure(r"setLDPowerEnable\(ON\)")

    def test_off_fail(self):
        self._failure(r"setLDPowerEnable\(OFF\).*Laser OFF is unconfirmed")

    def test_invalid(self):
        self._failure("pixel value")

    def test_wait(self):
        with spec.Spectrometer(__file__) as sdk:
            counter = iter(range(100))
            sdk.cancel = lambda: next(counter) > 12
            with self.assertRaises(InterruptedError):
                sdk.capture(dark=False)
