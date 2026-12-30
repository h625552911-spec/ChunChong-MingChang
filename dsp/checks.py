"""Reproducible quiet, offline checks with generated tones and impulses."""
from pathlib import Path
import tempfile

import numpy as np
import soundfile as sf

from .common import RATE, STEMS, TEST_WORK, read_stereo, sha256
from .melody import analyse
from .pitch import CEILING, peak4, transpose


def check(condition, message):
    if not condition:
        raise ValueError(message)


def _tone(frequency: float, n: int) -> np.ndarray:
    return np.sin(np.arange(n) * (2 * np.pi * frequency / RATE))


def _frequency(x: np.ndarray) -> float:
    # Interpolate the log magnitude around the dominant FFT bin.
    nfft = len(x) * 8
    spectrum = np.abs(np.fft.rfft(x * np.hanning(len(x)), nfft))
    peak = int(spectrum.argmax())
    a, b, c = np.log(spectrum[peak-1:peak+2] + 1e-16)
    return float((peak + 0.5 * (a-c)/(a-2*b+c)) * RATE / nfft)


def _pitch(folder: Path) -> list:
    n = 2 * RATE + 193
    x = np.zeros((n, 2), dtype="float32")
    clicks = [2400, 39000, 77000]
    x[clicks] = 0.9
    x[9600:33600] = 0.83 * _tone(440, 24000)[:, None]
    x[48000:72000, 0] = 0.7 * _tone(330, 24000)
    x[48000:72000, 1] = 0.7 * _tone(550, 24000)
    x[-6000:] = 0.6 * _tone(220, 6000)[:, None]
    for name, fmt in zip(STEMS, ["PCM_24", "FLOAT"]):
        sf.write(folder / name, x, RATE, subtype=fmt)
    hashes = [sha256(folder / name) for name in STEMS]
    zero = transpose(folder, 0)
    check(zero["status"] == "bypass" and not (folder / "pitch").exists(), "零调未旁路")
    results = []
    for k in range(-6, 7):
        if k == 0:
            continue
        dest = Path(transpose(folder, k)["dir"])
        check(dest.name == str(k), "缓存目录名称不正确")
        tracks = [read_stereo(dest / name, n) for name in STEMS]
        peak = max(peak4(y) for y in [*tracks, tracks[0] + tracks[1]])
        check(peak <= CEILING + 1e-5, "变调后峰值超限")
        metrics = {}
        for name, y in zip(STEMS, tracks):
            measured = [_frequency(y[14400:28800, 0]), _frequency(y[52800:67200, 0]),
                        _frequency(y[52800:67200, 1])]
            target = np.array([440., 330., 550.]) * 2**(k/12)
            cents = float(abs(1200 * np.log2(measured / target)).max())
            lags = [int(np.argmax(abs(y[a-960:a+960, 0]))) - 960 for a in clicks]
            mono_error = float(abs(y[14400:28800, 0] - y[14400:28800, 1]).max())
            tail = float(np.sqrt(np.mean(y[-960:]**2)))
            gap = float(np.max(abs(y[83000:85000])))
            metrics[name] = dict(hz=measured, max_error_cents=cents, click_lags_frames=lags,
                                 mono_error=mono_error, final_20ms_rms=tail, silent_gap_peak=gap)
            check(cents <= 5 and max(map(abs, lags)) <= 288 and mono_error < 0.0001
                  and tail > 0.03 and gap < 0.005, f"{k} {name} {metrics[name]}")
        results.append(dict(semitones=k, frames=n, max_peak_4x=peak, tracks=metrics))
    check(transpose(folder, -3)["status"] == "cached", "校验缓存未命中")
    check([sha256(folder / name) for name in STEMS] == hashes, "原始输入发生变化")
    return results


def _melody() -> dict:
    x = np.zeros(3 * RATE, dtype="float32")
    tests = [(0.2, 220., 57), (1., 440., 69), (1.8, 659.255, 76)]
    for t, frequency, _ in tests:
        start = round(t * RATE)
        x[start:start+24000] = 0.5 * _tone(frequency, 24000)
    x[120000:] = np.random.default_rng(14).normal(0, 0.08, len(x)-120000)
    x[41500:42400] = 0.6 * _tone(330, 900)
    data = analyse(np.column_stack((x, x)))
    points, midi = np.array(data["curve"]).T
    errors = []
    check(len(data["notes"]) == len(tests), "静音或噪声区间误报了音符")
    for (start, _, expected), note in zip(tests, data["notes"]):
        err = max(abs(note["start"]-start), abs(note["end"]-start-0.5))
        curve = midi[(points > start + 0.03) & (points < start + 0.47)]
        check(note["midi"] == expected and err < 0.035 and len(curve) >= 41, "音高或时长错误")
        errors.append(float(np.max(np.abs(curve - expected))) * 100)
    good = np.array([(points >= t-0.025) & (points <= t+0.525) for t, _, _ in tests])
    check(good.any(axis=0).all() and max(errors) < 2, "静音检测或基频曲线错误")
    return {"frequencies_hz": [hz for _, hz, _ in tests], "notes": data["notes"],
            "curve_max_error_cents": max(errors), "noise_or_rest_points": 0}


def synthetic() -> dict:
    TEST_WORK.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TEST_WORK, prefix="合成 信号 [测试] ") as td:
        return {"melody": _melody(), "pitch": _pitch(Path(td)), "zero_bypass": True,
                "cache_hit": True, "input_hashes_unchanged": True}


if __name__ == "__main__":
    result = synthetic()
    print(result["melody"])
    print(f'{len(result["pitch"])} nonzero keys passed, bypass and cache OK')
