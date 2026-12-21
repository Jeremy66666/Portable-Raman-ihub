// Windows PowerShell 5.1 compiles this against the installed managed wrrusb2a.dll.
// A single thread owns USB. stdin closure cancels a running capture between SDK calls.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using WRRUSB2_DLL;

public sealed class Hamamatsu
{
    const int Pixels = 2048;
    const int Capacity = 5;
    // See the manufacturer's DLL specification, page 37, guaranteed exposure range.
    const int ExposureUs = 100000;
    const int CycleUs = 200000;
    readonly WRRUSB2 usb = new WRRUSB2();
    long id;
    bool mustDisable;
    bool confirmedOff;
    bool restoreLow;
    Task<string> next;
    readonly List<string> steps = new List<string>();
    readonly List<string> failures = new List<string>();
    readonly Stopwatch elapsed = Stopwatch.StartNew();

    void Record(string step)
    {
        // No file writes, callbacks or console I/O during an exposure.
        steps.Add(elapsed.ElapsedMilliseconds + " ms " + step);
    }

    void Failed(Exception error)
    {
        string text = error.GetBaseException().Message;
        failures.Add(text);
        Record("ERROR " + text);
    }

    void Cleanup(Action action)
    {
        try { action(); }
        catch (Exception e) { Failed(e); }
    }

    static void Send(object message)
    {
        Console.WriteLine("RAMAN " + new JavaScriptSerializer().Serialize(message));
        Console.Out.Flush();
    }

    static void Check(long result, string operation)
    {
        if (result != 0)
            throw new InvalidOperationException("USB2_" + operation + " rc=" + result +
                " (" + ((Usb2Struct.Cusb2Err)result).ToString() + ")");
    }

    public static void Run(string mode)
    {
        Hamamatsu instrument = null;
        try {
            if (mode == "CHECK") {
                Send(new { sdk = typeof(WRRUSB2).Assembly.FullName });
            } else if (mode == "OPEN" || mode == "PROBE") {
                instrument = new Hamamatsu();
                instrument.Session(mode);
                if (instrument.failures.Count > 0)
                    throw new InvalidOperationException(instrument.failures[0]);
            } else throw new ArgumentException("Unknown mode");
            Send(new { closed = true });
        } catch (Exception e) {
            Send(new { error = instrument != null && instrument.failures.Count > 0
                           ? String.Join(" | cleanup: ", instrument.failures.ToArray())
                           : e.GetBaseException().Message,
                       steps = instrument == null ? null : instrument.steps,
                       laser_off = instrument != null && instrument.confirmedOff });
        }
    }

    void Session(string mode)
    {
        Check(usb.USB2_initialize(), "initialize");
        try {
            short[] ids = new short[8];
            ushort count = 0;
            Check(usb.USB2_getModuleConnectionList(ids, ref count), "getModuleConnectionList");
            if (count > ids.Length) throw new InvalidOperationException("Invalid module count");
            Array.Resize(ref ids, count);
            if (mode == "PROBE") {
                Send(new { count, ids });
                return;
            }
            if (count != 1 || ids[0] < 0)
                throw new InvalidOperationException("Expected one Hamamatsu module, found " + count);
            id = ids[0];
            Check(usb.USB2_open(id), "open");
            try {
                Send(Identify());
                string command;
                while ((command = next == null ? Console.ReadLine() : next.Result) != null) {
                    next = null;
                    steps.Clear();
                    elapsed.Restart();
                    if (command == "VERIFY_OFF") {
                        if (Enabled()) throw new InvalidOperationException("Laser enabled at motion check");
                        Send(new { laser_off = true, steps });
                        continue;
                    }
                    // Only a locally reviewed stationary operation can select a higher preset.
                    // The ordinary scan protocol still accepts just DARK and LOW.
                    if (command != "LOW" && command != "DARK") {
                        RunStationary(command);
                        return;
                    }
                    next = Task.Factory.StartNew<string>(Console.ReadLine);
                    ushort[] frame = Capture(command == "DARK", 1);
                    Send(new { frame, laser_off = true, steps });
                }
            } catch (Exception e) {
                if (failures.Count == 0) Failed(e);
                throw;
            } finally {
                if (mustDisable) Cleanup(Disable);
                Cleanup(() => Check(usb.USB2_close(id), "close"));
            }
        } catch (Exception e) {
            if (failures.Count == 0) Failed(e);
            throw;
        } finally {
            Cleanup(() => Check(usb.USB2_uninitialize(), "uninitialize"));
        }
    }

    void RunStationary(string command)
    {
        int level;
        switch (command) {
            case "MANUAL_LOW":    case "CHECK_LOW":    case "SHOT_LOW":    level = 1; break;
            case "MANUAL_MIDDLE": case "CHECK_MIDDLE": case "SHOT_MIDDLE": level = 2; break;
            case "MANUAL_HIGH":   case "CHECK_HIGH":   case "SHOT_HIGH":   level = 3; break;
            default:
                throw new InvalidOperationException("Unexpected capture request");
        }
        next = Task.Factory.StartNew<string>(Console.ReadLine);
        ushort[] frame = null;
        try {
            if (command.StartsWith("SHOT_", StringComparison.Ordinal))
                frame = Capture(false, level);
            else
                CheckEnableOnce(level, command.StartsWith("MANUAL_", StringComparison.Ordinal));
        } catch (Exception e) {
            if (failures.Count == 0) Failed(e);
        } finally {
            // Never restore a preset until we have a fresh disabled readback.
            if (mustDisable) Cleanup(Disable);
            if (restoreLow && confirmedOff && !mustDisable) Cleanup(RestoreLow);
            if (restoreLow)
                Failed(new InvalidOperationException(
                    "LOW reset not confirmed. A higher preset may remain set. Check the instrument."));
        }
        if (failures.Count > 0) throw new InvalidOperationException(failures[0]);
        if (!confirmedOff || mustDisable || restoreLow)
            throw new InvalidOperationException("Shutdown or LOW reset incomplete");
        Send(new { frame, enable_readback = true, power_code = level, laser_off = true, steps });
    }

    object Identify()
    {
        var module = new Usb2Struct.CModuleInformation();
        var spectro = new Usb2Struct.CSpectroInformation();
        var prop = new Usb2Struct.CModuleProperty();
        Check(usb.USB2_getModuleInformation(id, ref module), "getModuleInformation");
        Check(usb.USB2_getSpectroInformation(id, ref spectro), "getSpectroInformation");
        Check(usb.USB2_getModuleProperty(id, ref prop), "getModuleProperty");
        bool enabled = Enabled();
        if (prop.resolution < 1 || prop.resolution > 16)
            throw new InvalidOperationException("Invalid ADC width " + prop.resolution);
        return new {
            model = module.product, serial = module.serial, firmware = module.firmware,
            unit = spectro.unit, sensor = spectro.sensor, adc_bits = prop.resolution,
            saturation = (1 << prop.resolution) - 1, laser_enabled = enabled,
            exposure_us = ExposureUs, cycle_us = CycleUs, pixels = prop.pixel
        };
    }

    bool Enabled(bool trace = true)
    {
        confirmedOff = false;
        long state = -1;
        Check(usb.USB2_getLDPowerEnable(id, ref state), "getLDPowerEnable");
        if (trace || state != 1) Record("getLDPowerEnable=" + state);
        if (state != 0 && state != 1)
            throw new InvalidOperationException("Unknown laser state " + state);
        confirmedOff = state == 0;
        return state == 1;
    }

    void VerifyPower(int level, bool trace = true)
    {
        long power = 0;
        Check(usb.USB2_getLDPower(id, ref power), "getLDPower");
        if (trace || power != level) Record("getLDPower=" + power);
        if (power != level) throw new InvalidOperationException(
            "Power setting mismatch. Expected " + level + ", read " + power);
    }

    void RestoreLow()
    {
        mustDisable = true;
        VerifyOff("before LOW reset");
        mustDisable = true;
        Check(usb.USB2_setLDPower(id, 1), "setLDPower(reset LOW)");
        VerifyPower(1);
        VerifyOff("after LOW reset");
        Record("LOW restored while disabled");
        restoreLow = false;
    }

    void RequestOff()
    {
        confirmedOff = false;
        Check(usb.USB2_setLDPowerEnable(id, 0), "setLDPowerEnable(OFF)");
        Record("OFF command accepted");
    }

    void VerifyOff(string phase)
    {
        if (Enabled()) throw new InvalidOperationException(
            "Laser OFF not confirmed " + phase + " (enable=1)");
        mustDisable = false;
    }

    void Disable()
    {
        RequestOff();
        VerifyOff("during shutdown");
    }

    void Configure()
    {
        Check(usb.USB2_setCaptureMode(id, 0), "setCaptureMode");
        Check(usb.USB2_setTriggerMode(id, 0), "setTriggerMode");
        Check(usb.USB2_setDataCount(id, 1), "setDataCount");
        Check(usb.USB2_setDataTransmit(id, 1), "setDataTransmit");
        double exposure = 0, cycle = 0;
        Check(usb.USB2_getExposureTime(id, ref exposure), "getExposureTime");
        // Keep exposure <= cycle even when switching from the old 1 s setting.
        if (exposure > CycleUs)
            Check(usb.USB2_setExposureTime(id, ExposureUs), "setExposureTime");
        Check(usb.USB2_setExposureCycle(id, CycleUs), "setExposureCycle");
        Check(usb.USB2_setExposureTime(id, ExposureUs), "setExposureTime");
        Check(usb.USB2_getExposureTime(id, ref exposure), "getExposureTime");
        Check(usb.USB2_getExposureCycle(id, ref cycle), "getExposureCycle");
        if (exposure != ExposureUs || cycle != CycleUs)
            throw new InvalidOperationException("Exposure or cycle readback mismatch");
        Check(usb.USB2_setGain(id, 0, 0), "setGain");
        long width = 0, height = 0;
        Check(usb.USB2_getImageSize(id, ref width, ref height), "getImageSize");
        if (width != Pixels || height != 1)
            throw new InvalidOperationException("Unexpected frame size " + width + " x " + height);
    }

    void CancelCheck()
    {
        if (next.IsCompleted) throw new OperationCanceledException("Capture cancelled");
    }

    void EnablePower(int level, bool reapply, bool manual = false)
    {
        if (level < 1 || level > 3) throw new InvalidOperationException("Invalid power setting");
        restoreLow = level != 1;
        Check(usb.USB2_setLDPower(id, level), "setLDPower(preset)");
        Record("Preset accepted " + level);
        VerifyPower(level);
        CancelCheck();
        if (manual && elapsed.ElapsedMilliseconds >= 1000)
            throw new TimeoutException("Manual preflight stalled. Enable refused.");
        // Even an error from the enable call requires an OFF attempt.
        mustDisable = true;
        confirmedOff = false;
        Check(usb.USB2_setLDPowerEnable(id, 1), "setLDPowerEnable(ON)");
        Record("ON command accepted");
        CancelCheck();
        if (reapply) {
            // Qt's setLaserEnabledAndConfirm sends the selected level after ON.
            // Reapply only the same preset verified before enabling.
            Check(usb.USB2_setLDPower(id, level), "setLDPower(after ON)");
            Record("Preset reapplied after ON " + level);
            CancelCheck();
        }
        VerifyPower(level);
    }

    // One outstanding request at a time. The UI cannot queue up future permission.
    // EOF (including parent process exit), malformed input or loss of contact
    // returns to the same USB owner's OFF cleanup without waiting on the UI.
    void WaitForManualOff(int level)
    {
        var poll = Stopwatch.StartNew();
        Record("Manual control active");
        while (true) {
            Send(new { manual_on = true, power_code = level });
            if (!next.Wait(1000)) throw new TimeoutException("Local controller heartbeat lost");
            string reply = next.Result;
            if (reply == null) {
                Record("Manual control ended");
                return;
            }
            if (reply != "KEEP") throw new InvalidOperationException("Invalid manual control input");
            next = Task.Factory.StartNew<string>(Console.ReadLine);
            if (poll.ElapsedMilliseconds >= 400) {
                if (next.IsCompleted) {
                    if (next.Result == null) return;
                    throw new InvalidOperationException("Unexpected input before power check");
                }
                VerifyPower(level, false);
                if (next.IsCompleted) {
                    if (next.Result == null) return;
                    throw new InvalidOperationException("Unexpected input before enable check");
                }
                if (!Enabled(false)) throw new InvalidOperationException("Unexpected disable during manual control");
                poll.Restart();
            }
        }
    }

    void CheckEnableOnce(int level, bool manual)
    {
        Record((manual ? "Manual laser " : "Stationary enable check ") + level);
        CancelCheck();
        if (Enabled()) throw new InvalidOperationException("Laser already enabled");
        CancelCheck();
        try {
            EnablePower(level, true, manual);
            CancelCheck();
            if (!Enabled()) throw new InvalidOperationException("Enable readback was 0");
            if (manual) WaitForManualOff(level);
        } catch (Exception e) {
            Failed(e);
        } finally {
            // Never wait for another UI message before shutdown.
            if (mustDisable) {
                Cleanup(RequestOff);
                Cleanup(() => VerifyOff("after enable check"));
                if (mustDisable) Cleanup(Disable);
                mustDisable = true;
                Cleanup(() => VerifyOff("at end of enable check"));
            }
        }
        if (failures.Count > 0) throw new InvalidOperationException(failures[0]);
        if (!manual) CancelCheck();
    }

    ushort[] Capture(bool dark, int level)
    {
        Record(dark ? "DARK" : "Light frame at preset " + level);
        CancelCheck();
        if (Enabled()) throw new InvalidOperationException("Laser already enabled");
        Configure();
        Check(usb.USB2_allocateBuffer(id, Capacity), "allocateBuffer");
        bool started = false;
        ushort[] pixels = null;
        try {
            CancelCheck();
            if (!dark) EnablePower(level, false);
            CancelCheck();
            if (Enabled() == dark) throw new InvalidOperationException(dark ?
                "Laser enabled before DARK" : "Laser ON not confirmed before captureStart (enable=0)");
            CancelCheck();
            started = true;
            Check(usb.USB2_captureStart(id, Capacity), "captureStart");
            Record("captureStart succeeded");
            pixels = ReadOne();
            Record("Frame received");
        } catch (Exception e) {
            // Keep the first error even when closing the capture also fails.
            Failed(e);
        } finally {
            // Command OFF immediately, even on timeout, cancellation or enable failure.
            // Check after stopping acquisition and again after releasing the buffer.
            // A later OFF never makes an earlier failure into a valid measurement.
            if (mustDisable) Cleanup(RequestOff);
            if (started) Cleanup(() => {
                Check(usb.USB2_captureStop(id), "captureStop");
                Record("captureStop succeeded");
            });
            if (mustDisable) Cleanup(() => VerifyOff(started ? "after captureStop" : "before acquisition"));
            if (mustDisable) Cleanup(Disable);
            Cleanup(() => {
                Check(usb.USB2_releaseBuffer(id), "releaseBuffer");
                Record("Buffer released");
            });
            if (!dark) mustDisable = true;
            Cleanup(() => VerifyOff("after releaseBuffer"));
        }
        if (failures.Count > 0) throw new InvalidOperationException(failures[0]);
        return pixels;
    }

    ushort[] ReadOne()
    {
        var timer = Stopwatch.StartNew();
        while (timer.ElapsedMilliseconds < 8000) {
            CancelCheck();
            Thread.Sleep(25);
            CancelCheck();
            if (timer.ElapsedMilliseconds < CycleUs / 1000 + 150) continue;
            long frames = 0, last = -1;
            long result = usb.USB2_getCaptureStatus(id, ref frames, ref last);
            CancelCheck();
            if (timer.ElapsedMilliseconds >= 8000) break;
            if (result == 1) continue;  // Only this API returns 1 for "no frame yet".
            Check(result, "getCaptureStatus");
            if (frames == 0) continue;
            if (frames < 1 || frames > Capacity || last < 0 || last >= Capacity)
                throw new InvalidOperationException("Invalid frame metadata");
            long first = (last - frames + 1 + Capacity) % Capacity;
            var header = new ushort[256];
            var pixels = new ushort[Pixels];
            var times = new ulong[1];
            Check(usb.USB2_getImageHeaderData(id, ref header, ref pixels, first, 1, ref times),
                  "getImageHeaderData");
            if (header == null || header.Length == 0 || header[0] != 0 ||
                pixels == null || pixels.Length != Pixels)
                throw new InvalidOperationException("Incomplete or invalid frame");
            CancelCheck();
            if (timer.ElapsedMilliseconds >= 8000) break;
            return pixels;
        }
        throw new TimeoutException("No valid frame within 8 seconds");
    }
}
