"""Confidence-gated monophonic pitch hints. Never interpolate an unvoiced frame."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import parselmouth
from scipy import signal
from scipy.ndimage import median_filter

from .common import RATE, atomic_json, read_stereo, sha256


SR = 16000
HOP = 0.010
MIN_RUN = 5


def _supported(x: np.ndarray, centres: np.ndarray, hz: np.ndarray) -> np.ndarray:
    """Reject subharmonic locks with no energy at the proposed fundamental."""
    offsets = np.arange(-320, 320)
    win = np.hanning(len(offsets))
    win /= win.sum()
    keep = np.empty(len(hz), dtype=bool)
    for start in range(0, len(hz), 512):
        idx = slice(start, start + 512)
        frames = x[centres[idx, None] + offsets]
        energy = np.sum(frames**2 * win, axis=1)
        phase = hz[idx, None] * (2j * np.pi / SR) * offsets
        projection = np.sum(frames * win * np.exp(phase), axis=1)
        keep[idx] = 2 * np.abs(projection)**2 >= 0.08**2 * energy
    return keep


def _quantize(t: np.ndarray, midi: np.ndarray, duration: float) -> list[dict]:
    # Stable integer hints only. The curve keeps inflections even when no note is drawn.
    smoothed = median_filter(midi, size=5, mode="nearest")
    bins = np.empty(len(t), dtype=int)
    active = round(float(smoothed[0]))
    for i, pitch in enumerate(smoothed):
        if abs(pitch - active) > 0.65:
            active = round(float(pitch))
        bins[i] = active
    edges = np.r_[0, np.flatnonzero(np.diff(bins)) + 1, len(t)]
    return [{"start": round(max(0., float(t[a] - HOP / 2)), 6),
             "end": round(min(duration, float(t[b-1] + HOP / 2)), 6),
             "midi": int(bins[a])}
            for a, b in zip(edges[:-1], edges[1:]) if b - a >= MIN_RUN]


def analyse(audio: np.ndarray) -> dict:
    duration = len(audio) / RATE
    result = {"version": 1, "duration": duration, "notes": [], "curve": []}
    if duration < MIN_RUN * HOP:
        return result
    # A centred lead dominates the mid signal. Downsample with anti-aliasing and use a
    # zero-phase bandpass to reduce rumble and consonants without moving the time axis.
    x = signal.resample_poly(audio.mean(axis=1, dtype="float64"), 1, 3)
    sos = signal.butter(3, [65, 3800], btype="bandpass", fs=SR, output="sos")
    pad = SR // 10
    x = signal.sosfiltfilt(sos, np.pad(x, pad))
    if abs(x).max() < 0.0005:
        return result
    pitch = parselmouth.Sound(x, SR).to_pitch_ac(
        time_step=HOP, pitch_floor=72, pitch_ceiling=1250, very_accurate=True,
        silence_threshold=0.01, voicing_threshold=0.5, octave_cost=0.03)
    t = pitch.xs() - pad / SR
    hz = pitch.selected_array["frequency"]
    strength = pitch.selected_array["strength"]
    centres = np.rint(pitch.xs() * SR).astype(int)
    energy = np.r_[0., np.cumsum(x*x)]
    rms = np.sqrt((energy[centres+160] - energy[centres-160]) / 320)
    gate = max(0.0005, float(np.percentile(rms, 95)) * 10**(-31/20))
    valid = ((t >= 0) & (t < duration) & (rms >= gate) &
             (hz >= 72) & (hz <= 1250) & (strength >= 0.65))
    valid[valid] = _supported(x, centres[valid], hz[valid])
    # Split before smoothing. Isolated octave jumps at syllable edges must pass the
    # same duration test as a new note, and a rejected frame must remain empty.
    leaps = (valid[1:] & valid[:-1] &
             (np.maximum(hz[1:], hz[:-1]) > 2**(8/12) * np.minimum(hz[1:], hz[:-1])))
    edges = np.r_[0, np.flatnonzero((valid[1:] != valid[:-1]) | leaps) + 1, len(valid)]
    for a, b in zip(edges[:-1], edges[1:]):
        if not valid[a] or b - a < MIN_RUN:
            continue
        midi = median_filter(69 + 12 * np.log2(hz[a:b] / 440), size=3, mode="nearest")
        result["curve"].extend([[round(float(s), 6), round(float(m), 4)]
                                for s, m in zip(t[a:b], midi)])
        result["notes"].extend(_quantize(t[a:b], midi, duration))
    return result


def extract(folder: Path) -> dict:
    source = folder / "vocals.wav"
    output = folder / "melody.json"
    before = sha256(source)
    data = analyse(read_stereo(source))
    if sha256(source) != before:
        raise RuntimeError("分析期间原唱有变，已取消发布，请重试")
    atomic_json(output, data)
    return {"status": "analysed", "path": str(output), "duration": data["duration"],
            "notes": len(data["notes"]), "curve": len(data["curve"])}
