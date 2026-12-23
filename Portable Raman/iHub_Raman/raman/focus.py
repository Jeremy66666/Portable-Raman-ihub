"""Sample-independent focus metrics for dark-subtracted detector spectra."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from math import isfinite, sqrt
from statistics import median


MODE = "multi_metric"
VERSION = "multi_metric_v1"
MIN_SNR = 6.0
MIN_RETAINED = 0.60
MATCH_CM = 8.0
MAX_PEAKS = 5


@dataclass(frozen=True)
class Peak:
    shift: float
    height: float
    area: float


@dataclass(frozen=True)
class Spectrum:
    noise: float
    peaks: tuple[Peak, ...]

    @property
    def prominence(self):
        return self.peaks[0].height if self.peaks else 0.

    @property
    def snr(self):
        return self.prominence / self.noise

    @property
    def detected(self):
        return self.snr >= MIN_SNR

    @property
    def area(self):
        return sum(p.area for p in self.peaks)

    @property
    def score(self):
        # Fixed half-scales for this detector. No normalization to the maximum
        # of a sweep, which would make a noise-only sweep appear successful.
        p, s, a = self.prominence, self.snr, self.area
        return 100 * (.40 * p / (p + 600.) + .30 * s / (s + 16.) +
                      .30 * a / (a + 12000.))

    def summary(self):
        return dict(detected=self.detected, score=self.score, snr=self.snr,
                    prominence_counts=self.prominence, area_counts_cm_1=self.area,
                    noise_counts=self.noise, peak_count=len(self.peaks),
                    strongest_cm_1=self.peaks[0].shift if self.peaks else None)


def measure(axis, raw, dark):
    """Measure distinct supported features without a library of target bands."""
    if (len(raw) != len(axis) or len(raw) != len(dark) or len(axis) < 100
            or not all(isfinite(v) for v in axis)
            or any(a >= b for a, b in zip(axis, axis[1:]))
            or any(not isfinite(v) or v < 0 for frame in (raw, dark) for v in frame)):
        raise ValueError("Invalid focus frame, dark reference or spectral axis.")
    start, stop = bisect_left(axis, 250.), bisect_right(axis, 2400.)
    x = axis[start:stop]
    if len(x) < 100 or x[0] > 255 or x[-1] < 2395 or any(b-a > 5 for a,b in zip(x,x[1:])):
        raise ValueError("Insufficient spectral coverage for autofocus.")
    y = [v-d for v,d in zip(raw[start:stop], dark[start:stop])]
    diff = [b-a for a,b in zip(y,y[1:])]
    offset = median(diff)
    noise = max(1., median(abs(d-offset) for d in diff) / .954)
    # Use a median only for locating peaks. The unsmoothed neighbors must
    # support the feature, so one anomalous pixel cannot create a peak.
    smooth = [y[0]] + [sorted(y[i-1:i+2])[1] for i in range(1, len(y)-1)] + [y[-1]]
    candidates = []
    for i in range(2, len(x)-2):
        if not smooth[i-1] <= smooth[i] > smooth[i+1]:
            continue
        # Robust baseline on either side, specified in Raman shift units.
        w = x[i]
        l, r = bisect_left(x, w-34), bisect_right(x, w+34)
        if l == 0 or r == len(x):
            continue
        left, right = median(y[l:l+5]), median(y[r-5:r])
        slope = (right-left)/(x[r-3]-x[l+2])
        def contrast(j):
            return y[j]-left-slope*(x[j]-x[l+2])

        triplet = [contrast(j) for j in (i-1, i, i+1)]
        h = median(triplet)
        if h < 3 * noise or min(triplet) < max(1.5 * noise, .15 * h):
            continue
        # Integrate the contiguous positive band using the calibrated,
        # nonuniform spacing. Clip isolated spikes before integration.
        area = 0.
        for step in (-1, 1):
            j, prev = i, h
            while abs(x[j+step]-w) <= 20:
                k = j + step
                value = max(0., min(h, contrast(k)))
                area += (prev+value)*.5*abs(x[k]-x[j])
                if value <= noise:
                    break
                j, prev = k, value
        if area >= 4 * h:
            candidates.append(Peak(w, h, area))

    # Limit each local region to one contribution, regardless of pixel count.
    peaks = []
    for peak in sorted(candidates, key=lambda v: v.height, reverse=True):
        if peaks and peak.height < .20 * peaks[0].height:
            break
        if all(abs(peak.shift-p.shift) >= 40 for p in peaks):
            peaks.append(peak)
            if len(peaks) == MAX_PEAKS:
                break
    return Spectrum(noise, tuple(peaks))


def similarity(a, b):
    """Cosine on matched peak heights. Unmatched bands reduce agreement."""
    norm = sqrt(sum(p.height**2 for p in a.peaks)*sum(q.height**2 for q in b.peaks))
    if not norm:
        return 0.
    # Peaks are separated by >=40 cm^-1, so these matches are one-to-one.
    dot = sum(p.height*q.height for p in a.peaks for q in b.peaks
              if abs(p.shift-q.shift) <= MATCH_CM)
    return min(1., dot/norm)


class FocusUnconfirmed(RuntimeError):
    """A valid set of spectra could not establish a focus position."""


def _interior_peak(samples, coarse):
    label = "Coarse" if coarse else "Fine"
    if len(samples) < 3 or any(b[0] <= a[0] for a,b in zip(samples,samples[1:])):
        raise RuntimeError("Focus unconfirmed. Z did not advance through the search grid.")
    eligible = [i for i, (_, s) in enumerate(samples) if s.detected]
    if not eligible:
        raise FocusUnconfirmed(f"Focus unconfirmed. {label} scan has no supported peak above the noise threshold.")
    i = max(eligible, key=lambda j: samples[j][1].score)
    peak = samples[i][1]
    edges = (samples[0][1], samples[-1][1])
    if i in (0, len(samples)-1) or any(s.score >= peak.score for s in edges):
        raise FocusUnconfirmed(f"Focus unconfirmed. {label} maximum is at or tied with an edge.")
    return i, peak, edges


def choose(samples, *, coarse):
    """Original contrast rule for coarse sweeps and line/grid refinement."""
    i, peak, edges = _interior_peak(samples, coarse)
    rise = max((.12 if coarse else .05)*peak.prominence, 3*peak.noise)
    if any(peak.prominence-s.prominence < rise for s in edges):
        raise FocusUnconfirmed("Focus unconfirmed. The focus curve is too flat.")
    if not coarse and not any(
            s.prominence >= .25*peak.prominence and similarity(peak, s) >= .5
            for s in (samples[i-1][1], samples[i+1][1])):
        raise FocusUnconfirmed("Focus unconfirmed. No matching feature at an adjacent fine position.")
    return i


def autofocus_candidate(samples):
    """Select a fine position for an independent repeat, never a final result."""
    i, peak, edges = _interior_peak(samples, False)
    adjacent = (samples[i-1][1], samples[i+1][1])
    matches = [similarity(peak, s) for s in adjacent]
    ratios = [s.prominence / peak.prominence for s in adjacent]
    drops = [peak.prominence - edge.prominence for edge in edges]
    # Consistent adjacent spectra justify a repeat even on a broad focus curve.
    # Keep endpoint heights as diagnostics only for this path.
    supported = min(matches) >= .70 and min(ratios) >= .50 and any(s.detected for s in adjacent)
    if supported:
        rule = "neighbors"
    elif (min(drops) >= max(.05 * peak.prominence, 3 * peak.noise)
          and any(r >= .25 and m >= .5 for r, m in zip(ratios, matches))):
        rule = "contrast"
    else:
        raise FocusUnconfirmed("Focus unconfirmed. Insufficient support from neighboring fine spectra.")
    return i, dict(rule=rule, neighbor_similarity=matches, neighbor_snr=[s.snr for s in adjacent],
                   neighbor_height_ratio=ratios, edge_drop_counts=drops,
                   max_edge_counts=max(edge.prominence for edge in edges))


def _consistent_refinement(coarse, fine):
    return (fine.prominence >= MIN_RETAINED * coarse.prominence
            and similarity(coarse, fine) >= .5)


def check_refinement(coarse, fine):
    if not _consistent_refinement(coarse, fine):
        raise FocusUnconfirmed("Focus unconfirmed. Coarse and fine spectra do not agree.")


def confirmation(coarse, fine, repeat, *, evidence=None):
    """Use the independent frame at the selected position as the fourth metric."""
    agreement = similarity(fine, repeat)
    ratio = min(fine.prominence, repeat.prominence)/max(1., fine.prominence, repeat.prominence)
    stability = agreement * ratio
    confirmed = (repeat.detected and agreement >= .70 and ratio >= MIN_RETAINED
                 and repeat.prominence >= MIN_RETAINED * max(coarse.prominence, fine.prominence))
    if evidence is not None and evidence["rule"] == "neighbors":
        # Compare the fresh spectrum with the fine and coarse spectra at decision time.
        confirmed = (confirmed and _consistent_refinement(coarse, fine)
                     and similarity(coarse, repeat) >= .50)
    return dict(confirmed=confirmed, similarity=agreement, amplitude_ratio=ratio,
                repeatability=stability, confirmed_score=(
                    .80 * min(fine.score, repeat.score) + 20 * stability if confirmed else None))
