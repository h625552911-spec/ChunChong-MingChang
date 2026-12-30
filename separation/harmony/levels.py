"""One playback multiplier for three unscaled 48 kHz stems and all their subsets."""
import math

import numpy as np
from scipy import signal

TARGET = -19.9
CEILING = -1.
NAMES = ("instrumental", "lead", "backing")
# BS.1770 K-weighting at 48 kHz, high shelf followed by RLB.
K_WEIGHT = np.array([
    [1.53512485958697, -2.69169618940638, 1.19839281085285,
     1., -1.69065929318241, 0.73248077421585],
    [1., -2., 1., 1., -1.99004745483398, 0.99007225036621],
])
FIR = signal.firwin(129, .25, window=("kaiser", 8.6)).astype("f4")


def energies(x):
    # 400 ms windows, 100 ms hops. Preserve IIR state across blocks.
    step = 4800
    n = len(x) // step
    if n < 4:
        return np.empty(0)
    state = np.zeros((2, 2, 2))
    powers = np.empty(n)
    for i in range(0, n, 100):
        end = min(i + 100, n)
        y, state = signal.sosfilt(K_WEIGHT, x[i*step:end*step], axis=0, zi=state)
        y = y.reshape(end - i, step * 2)
        powers[i:end] = np.einsum("ij,ij->i", y, y) / step
    return np.convolve(powers, np.full(4, .25), mode="valid")


def integrated(values, gain_db=0.):
    e = values * 10 ** (gain_db / 10)
    active = e[e > 10 ** ((-70 + .691) / 10)]
    if not active.size or not np.isfinite(active).all():
        return None
    return -.691 + 10 * math.log10(float(active[active > active.mean() / 10].mean()))


def peaks4(tracks):
    """Interpolate each stem once, then check seven sums, including FIR tails."""
    peaks = np.zeros(7)
    guard, block = 20, 65536
    n = len(tracks[0])
    for a in range(0, n, block):
        b = min(n, a + block)
        x = np.stack([t[max(0, a-guard):b+guard].T for t in tracks])
        left, right = max(0, guard-a), max(0, b+guard-n)
        if left or right:
            x = np.pad(x, ((0, 0), (0, 0), (left, right)))
        y = signal.resample_poly(np.ascontiguousarray(x), 4, 1, axis=-1, window=FIR)
        span = slice(0 if not a else guard*4, None if b == n else (b-a+guard)*4)
        for inst, lead, bg in (x, y[:, :, span]):
            pair = inst + lead
            for i, samples in enumerate((inst, lead, pair, bg, inst+bg, lead+bg, pair+bg)):
                peaks[i] = max(peaks[i], float(samples.max()), -float(samples.min()))
    return {"+".join(name for i, name in enumerate(NAMES) if mask & (1 << i)): float(p)
            for mask, p in enumerate(peaks, 1)}


def playback(tracks):
    peaks = peaks4(tracks)
    peak = max(peaks.values())
    power = energies(tracks[0])
    lufs = integrated(power)
    level_db = 0.
    if lufs is not None:
        for _ in range(6):
            actual = integrated(power, level_db)
            if actual is None or abs(TARGET - actual) < .0001:
                break
            level_db = min(0., level_db + TARGET - actual)
    # Leave a tiny rounding margin for the player's float32 arithmetic.
    ceiling_db = CEILING - .001 - 20 * math.log10(peak) if peak else 0.
    gain_db = min(0., level_db, ceiling_db)
    gain = 10 ** (gain_db / 20)
    if not 0 < gain <= 1 or peak * gain > 10 ** (CEILING/20):
        raise ValueError("播放增益不安全")
    return gain, {"target_lufs": TARGET, "ceiling_dbtp": CEILING, "oversample": 4,
                  "instrumental_lufs": lufs, "played_instrumental_lufs": integrated(power, gain_db),
                  "mode": "K-weighted" if lufs is not None else "peak-only",
                  "peak4": peaks, "gain_db": gain_db,
                  "played_peak_dbtp": 20 * math.log10(peak * gain) if peak else None}
