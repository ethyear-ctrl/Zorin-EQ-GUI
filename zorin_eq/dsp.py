"""Biquad maths (RBJ Audio EQ Cookbook).

Every EQ band is sent to PipeWire's filter-chain as a `bq_raw` node, so the
coefficients are computed here. That lets a band change type, frequency,
gain or Q live, without restarting the audio graph.
"""
import cmath
import math

SAMPLE_RATE = 48000

FILTER_TYPES = [
    ("peaking", "Peak"),
    ("lowshelf", "Lo shelf"),
    ("highshelf", "Hi shelf"),
    ("lowpass", "Lo pass"),
    ("highpass", "Hi pass"),
    ("bandpass", "Band"),
    ("notch", "Notch"),
]
TYPE_LABELS = dict(FILTER_TYPES)
GAIN_TYPES = {"peaking", "lowshelf", "highshelf"}

IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

# Basic (graphic) EQ: 10 ISO octave bands, constant-Q peaking filters.
GRAPHIC_FREQS = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]
GRAPHIC_Q = 1.41


def coeffs(ftype, freq, gain_db=0.0, q=0.707, fs=SAMPLE_RATE):
    """Return normalised (b0, b1, b2, 1, a1, a2) for one biquad."""
    freq = min(max(float(freq), 10.0), fs * 0.49)
    q = max(float(q), 0.05)
    a = 10 ** (float(gain_db) / 40.0)
    w0 = 2 * math.pi * freq / fs
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2 * q)

    if ftype == "peaking":
        b0, b1, b2 = 1 + alpha * a, -2 * cw, 1 - alpha * a
        a0, a1, a2 = 1 + alpha / a, -2 * cw, 1 - alpha / a
    elif ftype in ("lowshelf", "highshelf"):
        sq = 2 * math.sqrt(a) * alpha
        if ftype == "lowshelf":
            b0 = a * ((a + 1) - (a - 1) * cw + sq)
            b1 = 2 * a * ((a - 1) - (a + 1) * cw)
            b2 = a * ((a + 1) - (a - 1) * cw - sq)
            a0 = (a + 1) + (a - 1) * cw + sq
            a1 = -2 * ((a - 1) + (a + 1) * cw)
            a2 = (a + 1) + (a - 1) * cw - sq
        else:
            b0 = a * ((a + 1) + (a - 1) * cw + sq)
            b1 = -2 * a * ((a - 1) + (a + 1) * cw)
            b2 = a * ((a + 1) + (a - 1) * cw - sq)
            a0 = (a + 1) - (a - 1) * cw + sq
            a1 = 2 * ((a - 1) - (a + 1) * cw)
            a2 = (a + 1) - (a - 1) * cw - sq
    elif ftype == "lowpass":
        b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    elif ftype == "highpass":
        b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    elif ftype == "bandpass":
        b0, b1, b2 = alpha, 0.0, -alpha
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    elif ftype == "notch":
        b0, b1, b2 = 1.0, -2 * cw, 1.0
        a0, a1, a2 = 1 + alpha, -2 * cw, 1 - alpha
    else:
        return IDENTITY
    return (b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0)


def magnitude_db(coeff_list, freq, fs=SAMPLE_RATE):
    """Combined magnitude (dB) of a cascade of biquads at one frequency."""
    z = cmath.exp(-1j * 2 * math.pi * freq / fs)
    z2 = z * z
    h = 1.0 + 0j
    for b0, b1, b2, _a0, a1, a2 in coeff_list:
        h *= (b0 + b1 * z + b2 * z2) / (1.0 + a1 * z + a2 * z2)
    return 20 * math.log10(max(abs(h), 1e-9))


def log_freqs(n=160, lo=20.0, hi=20000.0):
    r = math.log(hi / lo)
    return [lo * math.exp(r * i / (n - 1)) for i in range(n)]


def band_coeffs(output_cfg, fs=SAMPLE_RATE):
    """Coefficient list for an output's active EQ (basic or parametric)."""
    if output_cfg.get("mode") == "parametric":
        out = []
        for b in output_cfg.get("bands", []):
            if b.get("on", True):
                out.append(coeffs(b["type"], b["freq"], b.get("gain", 0.0), b.get("q", 1.0), fs))
        return out
    gains = output_cfg.get("graphic", [0.0] * len(GRAPHIC_FREQS))
    return [coeffs("peaking", f, g, GRAPHIC_Q, fs)
            for f, g in zip(GRAPHIC_FREQS, gains) if abs(g) > 1e-3]


def max_boost_db(output_cfg, fs=SAMPLE_RATE):
    """Peak of the response curve, used for automatic clipping headroom."""
    cl = band_coeffs(output_cfg, fs)
    if not cl:
        return 0.0
    return max(0.0, max(magnitude_db(cl, f, fs) for f in log_freqs(96)))
