"""Offline single-band fits and RamanSpectrumViewer CSV import. No device access."""
import csv
from math import exp, fsum, isfinite, log, sqrt
from pathlib import Path
from statistics import median


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Expected finite numeric spectral data.") from None
    if not isfinite(n):
        raise ValueError("Expected finite numeric spectral data.")
    return n


def read_viewer_csv(path):
    """Keep the exported axis and average only the declared frame columns.

    A dark-corrected or previously averaged export may hide ADC clipping.
    An empty saturated_pixels list means only that no stored value reached
    full scale. A Viewer file does not identify the detector serial number.
    """
    # Viewer exports may have local-code-page comments. Numeric fields and the
    # English column labels are ASCII, and bad bytes in a number fail parsing.
    with Path(path).open("r", encoding="utf-8-sig", errors="replace", newline="") as fp:
        reader = csv.reader(fp)
        fields = {}
        try:
            for row in reader:
                if not row:
                    continue
                key = "".join(row[0].lower().split())
                if key == "ramanshift[cm-1]":
                    break
                if len(row) > 1:
                    if key in fields:
                        raise ValueError("Duplicate measurement field in Viewer CSV.")
                    fields[key] = row[1].strip()
            else:
                raise ValueError("Choose a RamanSpectrumViewer CSV with a Raman shift column.")
            try:
                size = int(fields["sensorpixelnum"])
                frames = int(fields["measuredatacount"])
                source = _number(fields["sourcewavelength"])
                coefficients = [_number(fields[f"calibratevalue{i}"]) for i in range(6)]
                integration = _number(fields["integration[ms]"])
                averaging = int(fields["averaging"])
            except (KeyError, ValueError):
                raise ValueError("Incomplete Viewer CSV measurement settings.") from None
            if (size != 2048 or not 1 <= frames <= 10000 or not 0 < source < 1e5
                    or integration <= 0 or averaging < 1):
                raise ValueError("Invalid C15471 measurement settings in Viewer CSV.")
            if [s.strip() for s in row[1:1+frames]] != [str(i+1) for i in range(frames)]:
                raise ValueError("Viewer CSV frame numbers do not match the measurement count.")

            axis, counts, maxima = [], [], []
            for row in reader:
                if not row or not any(row):
                    continue
                if len(row) < frames+1 or len(axis) >= size:
                    raise ValueError("Viewer CSV has an unexpected number of pixels or frames.")
                shift = _number(row[0])
                if axis and shift <= axis[-1]:
                    raise ValueError("Viewer CSV Raman shifts must increase with pixel number.")
                axis.append(shift)
                values = [_number(s) for s in row[1:frames+1]]
                counts.append(fsum(values)/frames)
                maxima.append(max(values))
        except (csv.Error, OverflowError) as exc:
            raise ValueError("Invalid Viewer CSV values or structure.") from exc
    if len(axis) != size:
        raise ValueError("The Viewer CSV is missing detector pixels.")
    # Independent consistency checks. Preserve the saved axis even when a
    # spreadsheet has rounded the header coefficients in an archived export.
    header_error = 0.
    for pixel, shift in enumerate(axis, 1):
        wavelength = sum(c*pixel**i for i, c in enumerate(coefficients))
        if wavelength <= 0 or not isfinite(wavelength):
            raise ValueError("Invalid pixel wavelengths in Viewer header.")
        header_error = max(header_error, abs(1e7*(1/source-1/wavelength)-shift))
    dark_name = fields.get("darkname", "")
    return dict(phase="saved", format="RamanSpectrumViewer", shift_cm_1=axis, counts=counts,
                frame_count=frames, source_nm=source, dark_name=dark_name,
                measured_at=fields.get("date", ""), viewer_name=fields.get("name", ""),
                integration_ms=integration, averaging=averaging, coefficients=coefficients,
                max_counts=maxima, saturated_pixels=[i for i,v in enumerate(maxima) if v >= 65535],
                axis_residual_header=header_error,
                dark_subtracted=bool(dark_name))


def fit_peak(x, y, lo, hi, method):
    """Fit one positive peak on a linear background within the measured interval.

    Both Viewer models use the same center, FWHM and height parameterization.
    For each trial center and width, project out the line and solve the three
    linear coefficients analytically. Only two variables require a search.
    """
    if method == "Lorentzian":
        def shape(u):
            return 1. / (1. + 4*u*u)
    elif method == "Gaussian":
        exponent = -4*log(2.)

        def shape(u):
            return exp(exponent*u*u)
    else:
        raise ValueError("Choose Gaussian or Lorentzian.")

    lo, hi = _number(lo), _number(hi)
    if lo >= hi or len(x) != len(y):
        raise ValueError("Check the fit interval and spectrum length.")
    xs = [_number(v) for v in x]
    if any(a >= b for a, b in zip(xs, xs[1:])):
        raise ValueError("The Raman shift axis must increase.")
    section = [(v, _number(w)) for v, w in zip(xs, y) if lo <= v <= hi]
    n = len(section)
    if n < 8:
        raise ValueError("Select at least eight samples, including both sides of a peak.")
    xs, ys = zip(*section)
    origin = fsum(xs)/n
    dx = [v-origin for v in xs]
    xx = fsum(v*v for v in dx)
    mean = fsum(ys)/n
    trend = fsum(v*(w-mean) for v, w in zip(dx, ys))/xx
    residual = [w-mean-trend*v for v, w in zip(dx, ys)]
    energy = fsum(v*v for v in residual)
    if energy <= 1e-18 * max(1., fsum(w*w for w in ys)):
        raise ValueError("No peak above the linear background.")

    def evaluate(center, width):
        template = [shape((v-center)/width) for v in xs]
        base = fsum(template)/n
        slope = fsum(t*v for t, v in zip(template, dx))/xx
        norm = fsum((t-base-slope*v)**2 for t, v in zip(template, dx))
        signal = fsum(t*r for t, r in zip(template, residual))
        if norm < 1e-12 or signal <= 0:
            return None
        amplitude = signal/norm
        return (amplitude*signal, center, width, amplitude,
                mean-amplitude*base, trend-amplitude*slope)

    # Start at the strongest detrended sample. Width is in cm^-1, not pixels.
    k = max(range(n), key=residual.__getitem__)
    spacing = median(b-a for a, b in zip(xs, xs[1:]))
    span = xs[-1]-xs[0]
    best = None
    width = spacing
    while width <= span:
        candidate = evaluate(xs[k], width)
        if candidate and (best is None or candidate[0] > best[0]):
            best = candidate
        width *= sqrt(2.)
    if best is None:
        raise ValueError("No positive peak in the selected range.")

    step = best[2]/3.
    for _ in range(40):
        before = best
        for dc in (-step, 0., step):
            for dw in (-step, 0., step):
                center, width = before[1]+dc, before[2]+dw
                if not (xs[0] < center < xs[-1] and spacing <= width <= span):
                    continue
                trial = evaluate(center, width)
                if trial and trial[0] > best[0]:
                    best = trial
        if before == best:
            step /= 2
            if step < 1e-5:
                break

    explained, center, width, amplitude, baseline, slope = best
    if center-width/2 <= xs[0] or center+width/2 >= xs[-1] or width <= spacing*1.01:
        raise ValueError("Peak unresolved. Select an isolated peak with both flanks in range.")
    error = max(0., energy-explained)
    rmse = sqrt(error/n)
    if amplitude < 3*rmse or explained < .25*energy:
        raise ValueError("Poor single-peak fit. Check the background and select one peak.")

    def model(v):
        return baseline+slope*(v-origin)+amplitude*shape((v-center)/width)

    grid = [xs[0]+i*span/256 for i in range(257)]
    return dict(method=method, center=center, fwhm=width, amplitude=amplitude,
                peak_counts=model(center), rmse=rmse,
                r_squared=1-error/fsum((w-mean)**2 for w in ys),
                fitted=[(v, model(v)) for v in grid])
