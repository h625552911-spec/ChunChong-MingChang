"""Offline K-weighted programme loudness and stereo mix peaks at 48 kHz."""
import math

import numpy as np
from scipy import signal

from .common import RATE


TARGET_LUFS = -19.9
CEILING = 10**(-1 / 20)
# Reserve a little extra for interpolation and float32 rounding differences.
LIMIT = 10**(-1.1 / 20)
K_WEIGHT = np.array([
    [1.53512485958697, -2.69169618940638, 1.19839281085285,
     1., -1.69065929318241, 0.73248077421585],
    [1., -2., 1., 1., -1.99004745483398, 0.99007225036621],
])
FIR = signal.firwin(129, 0.25, window=("kaiser", 8.6)).astype(np.float32)


def _power(x):
    """BS.1770 stereo 400 ms blocks, 75% overlap. Zero pad only short measurement inputs."""
    hop = RATE // 10
    if len(x) < 4*hop:
        x = np.pad(x, ((0, 4*hop-len(x)), (0, 0)))
    count = len(x) // hop
    state = np.zeros((2, 2, 2))
    power = np.empty(count)
    for start in range(0, count, 100):
        end = min(count, start+100)
        y, state = signal.sosfilt(K_WEIGHT, x[start*hop:end*hop], axis=0, zi=state)
        y = y.reshape(end-start, hop*2)
        power[start:end] = np.einsum("ij,ij->i", y, y) / hop
    return np.convolve(power, np.full(4, 0.25), mode="valid")


def _integrated(power, gain_db=0.0):
    scaled = power * 10**(gain_db/10)
    gated = scaled[scaled > 10**((-70+0.691)/10)]
    if not len(gated):
        return None
    return -0.691 + 10*math.log10(float(gated[gated > gated.mean()/10].mean()))


def combinations(names):
    """All nonempty subsets, preserving the original two-track peak key names."""
    result = {}
    for mask in range(1, 1 << len(names)):
        indices = tuple(i for i in range(len(names)) if mask & (1 << i))
        label = "+".join(names[i] for i in indices) if len(indices) < len(names) else "sum"
        result[label] = indices
    return result


def peaks4(tracks):
    """Interpolate each track once per block, then measure every toggle combination."""
    mixes = combinations(tuple(tracks))
    peaks = dict.fromkeys(mixes, 0.)
    n = len(next(iter(tracks.values())))
    block, guard = 65536, 20
    for a in range(0, n, block):
        b = min(n, a+block)
        x = np.stack([v[max(0,a-guard):b+guard].T for v in tracks.values()])
        left, right = max(0, guard-a), max(0, b+guard-n)
        if left or right:
            x = np.pad(x, ((0,0),(0,0),(left,right)))
        up = signal.resample_poly(np.ascontiguousarray(x), 4, 1, axis=-1, window=FIR)
        # At the file boundaries include the FIR's leading/trailing zero-padded response.
        span = slice(0 if a == 0 else 4*guard, None if b == n else 4*(b-a+guard))
        for samples in (x, up[:,:,span]):
            for key, indices in mixes.items():
                y = samples[indices[0]]
                for i in indices[1:]:
                    y = y + samples[i]
                high, low = float(y.max()), float(y.min())
                if not math.isfinite(high) or not math.isfinite(low):
                    raise ValueError("混合电平超出有限范围")
                peaks[key] = max(peaks[key], high, -low)
    return peaks


def peak4(audio):
    return peaks4({"track": audio})["sum"]


def apply_gain(tracks):
    """One constant multiplier for all frames/channels/tracks, without amplification."""
    power = _power(tracks["instrumental.wav"])
    before = _integrated(power)
    gain_db = 0.
    if before is not None and before > TARGET_LUFS:
        gain_db = TARGET_LUFS - before
        for _ in range(5):
            measured = _integrated(power, gain_db)
            if measured is None or abs(TARGET_LUFS-measured) < 0.0001:
                break
            gain_db = min(0., gain_db + TARGET_LUFS-measured)
    peaks = peaks4(tracks)
    gain = np.float32(min(1., 10**(gain_db/20), LIMIT/max(LIMIT, *peaks.values())))
    if not np.isfinite(gain) or gain <= 0:
        raise ValueError("变调增益无效")
    for y in tracks.values():
        y *= gain
    gain_db = 20*math.log10(float(gain))
    return {"gain_db": gain_db, "target_lufs": TARGET_LUFS,
            "instrumental_lufs_before": before, "instrumental_lufs": _integrated(power, gain_db),
            "peaks_4x": {key:v*float(gain) for key,v in peaks.items()}}
