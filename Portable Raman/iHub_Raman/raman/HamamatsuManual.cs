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
    // C15471 data sheet and RamanSpectrumViewer §5-3 specify 100..10000 ms.
    // DLL spec pp. 37, 39 uses microseconds. Keep its 100 ms guaranteed
    // setting as the default, with a 100 ms transfer allowance at every setting.
    const int DefaultUs = 100000;
    int ExposureUs = DefaultUs;
    int CycleUs { get { return ExposureUs + 100000; } }
    int FrameTimeoutMs { get { return 8000 + (ExposureUs - DefaultUs) / 1000; } }
    bool restoreTiming;
    readonly WRRUSB2 usb = new WRRUSB2();
    long id;
    bool mustDisable;
    bool confirmedOff;
    bool offCommandFailed;
    bool restoreLow;
    bool liveCapturing;
    bool stoppingCapture;
    string shutdownPhase;
    int liveFrames;
    ushort[] finalFocusFrame;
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
                // The SDK owner holds this across initialize, close and
                // uninitialize, even if its Python caller has timed out.
                bool owner;
                using (var lease = new Mutex(true, @"Local\PCL_C15471_" + Environment.GetEnvironmentVariable("RAMAN_SENSOR_SERIAL") + "_SDK", out owner)) {
                    if (!owner) throw new InvalidOperationException("Raman SDK still in use. Check shutdown.");
                    try {
                        instrument = new Hamamatsu();
                        instrument.Session(mode);
                    } finally { lease.ReleaseMutex(); }
                }
                if (instrument.failures.Count > 0)
                    throw new InvalidOperationException(instrument.failures[0]);
            } else throw new ArgumentException("Unknown mode");
            Send(new { closed = true });
        } catch (Exception e) {
            Send(new { error = instrument != null && instrument.failures.Count > 0
                           ? String.Join(" | cleanup: ", instrument.failures.ToArray())
                           : e.GetBaseException().Message,
                       steps = instrument == null ? null : instrument.steps,
                       laser_off = instrument != null && instrument.confirmedOff && !instrument.offCommandFailed });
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
                    const string integration = "INTEGRATION_MS ";
                    if (command.StartsWith(integration, StringComparison.Ordinal)) {
                        int ms;
                        if (!Int32.TryParse(command.Substring(integration.Length),
                                System.Globalization.NumberStyles.None,
                                System.Globalization.CultureInfo.InvariantCulture, out ms)
                                || ms < 100 || ms > 10000)
                            throw new ArgumentException("Invalid integration time");
                        VerifyOff("before timing change");
                        ExposureUs = ms * 1000;
                        restoreTiming = true;
                        SetTiming();
                        VerifyOff("after timing change");
                        Send(new { laser_off = true, exposure_us = ExposureUs, cycle_us = CycleUs, steps });
                        continue;
                    }
                    if (command == "PREVIEW_DARK") {
                        PreviewDark();
                        return;
                    }
                    if (command == "VERIFY_OFF") {
                        if (Enabled()) throw new InvalidOperationException("Laser enabled at motion check");
                        Send(new { laser_off = true, steps });
                        continue;
                    }
                    if (ExposureUs != DefaultUs && command != "DARK" &&
                            !command.StartsWith("MANUAL_", StringComparison.Ordinal))
                        throw new InvalidOperationException("Custom integration is for manual and dark captures only");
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
                if (restoreTiming && confirmedOff && !mustDisable && !liveCapturing)
                    Cleanup(RestoreTiming);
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
        // A final repeat is never another live heartbeat. Stop and verify before
        // serializing the pixels. Any cleanup failure still reaches the caller.
        if (finalFocusFrame != null && confirmedOff && !mustDisable && !offCommandFailed)
            Send(new { focus_frame = finalFocusFrame, power_code = level, laser_off = true });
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
        try {
            Check(usb.USB2_setLDPowerEnable(id, 0), "setLDPowerEnable(OFF)");
        } catch {
            // Continue all verification and cleanup. A later disabled reading
            // must never convert a rejected OFF request into confirmed shutdown.
            offCommandFailed = true;
            throw;
        }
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

    void RestoreTiming()
    {
        VerifyOff("before restoring detector timing");
        ExposureUs = DefaultUs;
        SetTiming();
        VerifyOff("after restoring detector timing");
    }

    void SetTiming()
    {
        double exposure = 0, cycle = 0;
        Check(usb.USB2_getExposureTime(id, ref exposure), "getExposureTime");
        // Shorten the exposure before shortening its cycle. In the other
        // direction, lengthen the cycle first. Check the actual SDK values.
        if (exposure > ExposureUs)
            Check(usb.USB2_setExposureTime(id, ExposureUs), "setExposureTime");
        Check(usb.USB2_setExposureCycle(id, CycleUs), "setExposureCycle");
        Check(usb.USB2_setExposureTime(id, ExposureUs), "setExposureTime");
        Check(usb.USB2_getExposureTime(id, ref exposure), "getExposureTime");
        Check(usb.USB2_getExposureCycle(id, ref cycle), "getExposureCycle");
        if (exposure != ExposureUs || cycle != CycleUs)
            throw new InvalidOperationException("Exposure or cycle readback mismatch");
    }

    void Configure()
    {
        Check(usb.USB2_setCaptureMode(id, 0), "setCaptureMode");
        Check(usb.USB2_setTriggerMode(id, 0), "setTriggerMode");
        Check(usb.USB2_setDataCount(id, 1), "setDataCount");
        Check(usb.USB2_setDataTransmit(id, 1), "setDataTransmit");
        SetTiming();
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

    // A dedicated detector-only check. This path never calls EnablePower or a
    // laser setter. Level zero is a protocol tag, not a hardware power code.
    void PreviewDark()
    {
        next = Task.Factory.StartNew<string>(Console.ReadLine);
        VerifyOff("before dark preview");
        Configure();
        Check(usb.USB2_allocateBuffer(id, Capacity), "allocateBuffer");
        try {
            VerifyOff("at dark preview start");
            StreamFrames(0);
        } finally {
            ReleaseLiveBuffer();
            VerifyOff("after dark preview");
        }
        if (failures.Count != 0) throw new InvalidOperationException(failures[0]);
        Send(new { dark_preview_done = true, laser_off = true, steps });
    }

    void StopLiveCapture()
    {
        if (!liveCapturing) return;
        stoppingCapture = true;
        shutdownPhase = "captureStop";
        Check(usb.USB2_captureStop(id), "captureStop");
        shutdownPhase = null;
        liveCapturing = false;
        stoppingCapture = false;
    }

    // The timer never touches USB. It records where the single SDK owner is
    // waiting, even if the DLL prevents the final report from reaching Python.
    void ReportStall(object unused)
    {
        string phase = Interlocked.Exchange(ref shutdownPhase, null);
        if (phase == null) return;
        try { Console.WriteLine("RAMAN_WAIT " + phase); }
        catch (Exception) { /* The parent may have disconnected. */ }
    }

    void ReleaseLiveBuffer()
    {
        Cleanup(StopLiveCapture);
        Cleanup(() => Check(usb.USB2_releaseBuffer(id), "releaseBuffer"));
        Record("Detector frames completed " + liveFrames);
    }

    bool EndOfSession()
    {
        if (!next.IsCompleted) return false;
        if (next.Result == null) return true;
        throw new InvalidOperationException("Unexpected input during detector operation");
    }

    // Send at most one frame with each heartbeat. A full output pipe must not
    // strand the USB owner. The same one-second deadline covers write and reply.
    string ExchangeFrame(int level, ushort[] pixels)
    {
        var clock = Stopwatch.StartNew();
        var packet = new { manual_on = level != 0, dark_preview = level == 0,
                           power_code = level, capturing = liveCapturing, frame = pixels };
        var sending = Task.Factory.StartNew(() => Send(packet));
        while (!sending.Wait(20)) {
            if (next.IsCompleted && next.Result == null) return null;
            if (clock.ElapsedMilliseconds >= 1000)
                throw new TimeoutException("Local detector output stalled");
        }
        int remaining = 1000 - (int)clock.ElapsedMilliseconds;
        if (remaining <= 0 || !next.Wait(remaining))
            throw new TimeoutException("Local controller heartbeat lost");
        string reply = next.Result;
        if (reply != null) next = Task.Factory.StartNew<string>(Console.ReadLine);
        return reply;
    }

    // Poll between acknowledgements, never in an eight-second blocking wait.
    // KEEP only refreshes supervision. FRAME authorizes exactly one fresh read.
    void StreamFrames(int level)
    {
        var poll = Stopwatch.StartNew();
        var timer = new Stopwatch();
        ushort[] frame = null;
        bool lastFocus = false;
        Record(level == 0 ? "Dark preview active" : "Manual control active");
        while (true) {
            if (EndOfSession()) return;
            string reply = ExchangeFrame(level, frame);
            frame = null;
            if (reply == null) {
                Record("Local control ended");
                return;
            }
            bool terminal = level == 1 && reply == "FRAME_LAST";
            bool start = reply == "FRAME" || terminal;
            if ((!start && reply != "KEEP") || (start && liveCapturing))
                throw new InvalidOperationException("Invalid detector request");
            // Keep the controller heartbeat active during integration. Query LD
            // immediately before and after a frame, never inside a capture.
            if (!liveCapturing && (start || poll.ElapsedMilliseconds >= 400)) {
                if (EndOfSession()) return;
                if (level != 0) VerifyPower(level, false);
                if (EndOfSession()) return;
                if (Enabled(false) != (level != 0))
                    throw new InvalidOperationException("Unexpected laser state during preview");
                poll.Restart();
            }
            if (EndOfSession()) return;
            if (start) {
                lastFocus = terminal;
                liveCapturing = true;
                timer.Restart();
                // One requested spectrum. Capacity is the allocated ring size.
                Check(usb.USB2_captureStart(id, 1), "captureStart");
            } else if (liveCapturing && timer.ElapsedMilliseconds >= CycleUs / 1000 + 150) {
                CheckFrameDeadline(timer);
                frame = PollFrame(timer);
                if (EndOfSession()) return;
                if (frame == null) continue;
                StopLiveCapture();
                poll.Restart();
                if (EndOfSession()) return;
                if (level != 0) VerifyPower(level, false);
                if (EndOfSession()) return;
                if (Enabled(false) != (level != 0))
                    throw new InvalidOperationException("Laser state changed during a frame");
                liveFrames++;
                if (lastFocus) {
                    // Return directly into CheckEnableOnce's shutdown block.
                    // No more keep-alive replies or captures are accepted.
                    finalFocusFrame = frame;
                    Record("Auto Focus final frame acquired");
                    return;
                }
            }
        }
    }

    void CheckEnableOnce(int level, bool manual)
    {
        Record((manual ? "Manual laser " : "Stationary enable check ") + level);
        CancelCheck();
        if (Enabled()) throw new InvalidOperationException("Laser already enabled");
        CancelCheck();
        bool allocated = false;
        Timer diagnostic = null;
        try {
            if (manual) {
                diagnostic = new Timer(ReportStall, null, 500, 500);
                Configure();
                CancelCheck();
                Check(usb.USB2_allocateBuffer(id, Capacity), "allocateBuffer");
                allocated = true;
                CancelCheck();
            }
            EnablePower(level, true, manual);
            CancelCheck();
            if (!Enabled()) throw new InvalidOperationException("Enable readback was 0");
            if (manual) StreamFrames(level);
        } catch (Exception e) {
            Failed(e);
        } finally {
            // Viewer section 6-2: stop the measurement before switching LD.
            // Never wait for a complete frame. A stop error cannot skip OFF.
            try {
                if (mustDisable) {
                    try {
                        if (liveCapturing && !stoppingCapture)
                            Cleanup(StopLiveCapture);
                    } finally {
                        shutdownPhase = "setLDPowerEnable(OFF)";
                        Cleanup(RequestOff);
                    }
                    shutdownPhase = "OFF readback";
                    Cleanup(() => VerifyOff("after enable check"));
                    if (mustDisable) Cleanup(Disable);
                    mustDisable = true;
                    Cleanup(() => VerifyOff("at end of enable check"));
                }
                if (allocated) {
                    shutdownPhase = "detector cleanup";
                    ReleaseLiveBuffer();
                    shutdownPhase = "final OFF readback";
                    mustDisable = true;
                    Cleanup(() => VerifyOff("after manual buffer release"));
                }
            } finally {
                shutdownPhase = null;
                if (diagnostic != null) diagnostic.Dispose();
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

    void CheckFrameDeadline(Stopwatch timer)
    {
        if (timer.ElapsedMilliseconds >= FrameTimeoutMs)
            throw new TimeoutException("No valid frame within " + (FrameTimeoutMs / 1000.0) + " seconds");
    }

    ushort[] ReadOne()
    {
        var timer = Stopwatch.StartNew();
        while (true) {
            CancelCheck();
            Thread.Sleep(25);
            CancelCheck();
            CheckFrameDeadline(timer);
            if (timer.ElapsedMilliseconds < CycleUs / 1000 + 150) continue;
            ushort[] pixels = PollFrame(timer);
            CancelCheck();
            if (pixels != null) return pixels;
        }
    }

    ushort[] PollFrame(Stopwatch timer)
    {
        long frames = 0, last = -1;
        long result = usb.USB2_getCaptureStatus(id, ref frames, ref last);
        CheckFrameDeadline(timer);
        if (result == 1) return null;  // Only this API returns 1 for "no frame yet".
        Check(result, "getCaptureStatus");
        if (frames == 0 || next.IsCompleted) return null;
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
        CheckFrameDeadline(timer);
        return pixels;
    }
}
