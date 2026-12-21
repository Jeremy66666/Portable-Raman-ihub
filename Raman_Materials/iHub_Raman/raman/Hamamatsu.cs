// Windows PowerShell 5.1 compiles this against the installed managed wrrusb2a.dll.
// A single thread owns USB. stdin closure cancels a running capture between SDK calls.
using System;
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
    Task<string> next;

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
            } else throw new ArgumentException("Unknown mode");
            Send(new { closed = true });
        } catch (Exception e) {
            Send(new { error = e.GetBaseException().Message,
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
                    if (command != "LOW" && command != "DARK")
                        throw new InvalidOperationException("Unexpected capture request");
                    // No pipelining. Any extra input or EOF during a capture means stop.
                    next = Task.Factory.StartNew<string>(Console.ReadLine);
                    ushort[] frame = Capture(command == "DARK");
                    Send(new { frame, laser_off = true });
                }
            } finally {
                try { if (mustDisable) Disable(); }
                finally { Check(usb.USB2_close(id), "close"); }
            }
        } finally {
            Check(usb.USB2_uninitialize(), "uninitialize");
        }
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

    bool Enabled()
    {
        confirmedOff = false;
        long state = -1;
        Check(usb.USB2_getLDPowerEnable(id, ref state), "getLDPowerEnable");
        if (state != 0 && state != 1)
            throw new InvalidOperationException("Unknown laser state " + state);
        confirmedOff = state == 0;
        return state == 1;
    }

    void VerifyLow()
    {
        long power = 0;
        Check(usb.USB2_getLDPower(id, ref power), "getLDPower");
        if (power != 1) throw new InvalidOperationException("LOW power not confirmed");
    }

    void Disable()
    {
        Check(usb.USB2_setLDPowerEnable(id, 0), "setLDPowerEnable(OFF)");
        if (Enabled()) throw new InvalidOperationException("Laser OFF not confirmed");
        mustDisable = false;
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

    ushort[] Capture(bool dark)
    {
        CancelCheck();
        if (Enabled()) throw new InvalidOperationException("Laser already enabled");
        Configure();
        Check(usb.USB2_allocateBuffer(id, Capacity), "allocateBuffer");
        bool started = false;
        try {
            CancelCheck();
            if (!dark) {
                Check(usb.USB2_setLDPower(id, 1), "setLDPower(LOW)");
                VerifyLow();
                CancelCheck();
                // An error from the enable call still requires an OFF attempt.
                mustDisable = true;
                confirmedOff = false;
                Check(usb.USB2_setLDPowerEnable(id, 1), "setLDPowerEnable(ON)");
                VerifyLow();
            }
            if (Enabled() == dark) throw new InvalidOperationException("Unexpected laser state");
            CancelCheck();
            started = true;
            Check(usb.USB2_captureStart(id, Capacity), "captureStart");
            return ReadOne();
        } finally {
            // Never acknowledge a point until OFF, acquisition stop and buffer release.
            // Retry OFF after captureStop if the first attempt failed.
            try {
                try { if (mustDisable) Disable(); }
                finally { if (started) Check(usb.USB2_captureStop(id), "captureStop"); }
            } finally {
                try { if (mustDisable) Disable(); }
                finally { Check(usb.USB2_releaseBuffer(id), "releaseBuffer"); }
            }
            // If the final readback fails after a light shot, retry OFF at session exit.
            mustDisable = !dark;
            if (Enabled()) throw new InvalidOperationException("Laser OFF not confirmed");
            mustDisable = false;
        }
    }

    ushort[] ReadOne()
    {
        var timer = Stopwatch.StartNew();
        while (timer.ElapsedMilliseconds < 8000) {
            CancelCheck();
            Thread.Sleep(25);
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
