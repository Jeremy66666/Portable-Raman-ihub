"""Offline screen for a resolved feature near the silicon reference line.

This is a local contrast check, not material identification or a focus metric.
The thresholds are screening heuristics, not a calibration or acceptance standard.
"""
from math import isfinite
from statistics import median


REFERENCE = 520.7
TOLERANCE = 8.0
MIN_SNR = 6.0


def _half_height(x, signal, peak, direction):
    """Interpolate the first half-height crossing on one side of the peak."""
    half = signal[peak] / 2
    i = peak
    while 0 <= i + direction < len(x):
        j = i + direction
        if signal[j] <= half:
            fraction = (signal[i] - half) / (signal[i] - signal[j])
            return x[i] + fraction * (x[j] - x[i])
        i = j
    return None


def analyze(axis, raw, dark, saturation):
    """Return a JSON-safe result for one raw frame and its matched dark frame.

    Use the sampled peak location. SNR is the median contrast over the peak
    pixel and its neighbors divided by the robust sideband noise estimate.
    """
    result = dict(detected=False, peak_cm_1=None, snr=0.0, reference_cm_1=REFERENCE,
                  tolerance_cm_1=TOLERANCE, min_snr=MIN_SNR, noise_counts=None,
                  peak_height_counts=None, fwhm_cm_1=None)

    def reject(reason, summary):
        return dict(result, reason=reason, summary=summary)

    try:
        axis, raw, dark = (list(map(float, data)) for data in (axis, raw, dark))
        saturation = float(saturation)
    except (TypeError, ValueError, OverflowError):
        return reject("invalid", "Invalid spectrum or dark reference.")
    if (not axis or len(axis) != len(raw) or len(raw) != len(dark)
            or not isfinite(saturation) or saturation <= 0
            or not all(isfinite(x) for x in axis)
            or any(a >= b for a, b in zip(axis, axis[1:]))
            or any(not isfinite(y) or y < 0 for frame in (raw, dark) for y in frame)):
        return reject("invalid", "Invalid spectrum or dark reference.")
    if max(max(raw), max(dark)) >= saturation:
        return reject("saturated", "Saturated spectrum or dark reference. Peak check skipped.")

    # Medians on opposite sides of the line resist occasional bad pixels.
    # Interpolate between them to remove a linear fluorescence background.
    indices = [i for i, x in enumerate(axis) if abs(x - REFERENCE) <= 65]
    x = [axis[i] for i in indices]
    y = [raw[i] - dark[i] for i in indices]
    left = [i for i, v in enumerate(x) if v <= REFERENCE - 25]
    right = [i for i, v in enumerate(x) if v >= REFERENCE + 25]
    if min(len(left), len(right)) < 6 or any(b - a > 5 for a, b in zip(x, x[1:])):
        return reject("coverage", "Insufficient spectral coverage near 520.7 cm⁻¹.")

    def anchor(band):
        return median(x[i] for i in band), median(y[i] for i in band)

    x1, y1 = anchor(left)
    x2, y2 = anchor(right)
    slope = (y2 - y1) / (x2 - x1)
    signal = [counts - y1 - slope * (v - x1) for v, counts in zip(x, y)]
    sidebands = [signal[i] for i in left + right]
    center = median(sidebands)
    noise = max(1.0, 1.4826 * median(abs(v - center) for v in sidebands))
    result["noise_counts"] = noise

    candidates = []
    for i in range(1, len(x) - 1):
        if abs(x[i] - REFERENCE) > TOLERANCE:
            continue
        a, peak, b = signal[i - 1:i + 2]
        if peak < a or peak <= b or peak <= 0:
            continue
        # Require contiguous support on both sides, even for a large spike.
        snr = median((a, peak, b)) / noise
        if min(a, b) < max(3 * noise, 0.15 * peak):
            continue
        lo = _half_height(x, signal, i, -1)
        hi = _half_height(x, signal, i, 1)
        if lo is None or hi is None or hi - lo > 30:
            continue
        candidates.append((snr, i, hi - lo))

    if not candidates:
        return reject("no_peak", "No resolved peak near 520.7 cm⁻¹.")
    snr, i, width = max(candidates)
    result.update(snr=snr, peak_height_counts=signal[i], fwhm_cm_1=width)
    if snr < MIN_SNR:
        return reject("weak", f"Weak feature near 520.7 cm⁻¹ (SNR {snr:.1f}).")
    return dict(result, detected=True, peak_cm_1=x[i], reason="peak",
                summary=f"Peak at {x[i]:.1f} cm⁻¹ (SNR {snr:.1f}).")
