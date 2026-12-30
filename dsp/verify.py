"""Compare an existing song render to the local recording and run synthetic checks."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import subprocess

import numpy as np
import soundfile as sf
from scipy import signal

from .checks import check, synthetic
from .common import RATE, atomic_json, read_stereo, sha256
from .levels import CEILING, peaks4
from .melody import analyse
from .pitch import _existing, _valid
from .pitch_inputs import inputs, check_reconstruction, local


def _source(path: Path, ffmpeg: str) -> dict:
    raw = subprocess.check_output([ffmpeg, "-v", "error", "-nostdin", "-xerror", "-i", str(path),
                                   "-map", "0:a:0", "-vn", "-acodec", "pcm_f32le", "-f", "f32le", "-"])
    check(len(raw) % 8 == 0, "原件解码字节数异常")
    return {"file": path.name, "sha256": sha256(path), "decoded_f32le_sha256": hashlib.sha256(raw).hexdigest(),
            "frames": len(raw) // 8, "duration": len(raw) / 8 / RATE}


def _envelope(audio: np.ndarray) -> np.ndarray:
    # 1 ms bins smoothed over 10 ms reduce sensitivity to carrier phase.
    power = (audio[:len(audio)//48*48]**2).reshape(-1, 96).mean(axis=1)
    return np.log(1e-3 + np.sqrt(np.convolve(power, np.ones(10)/10, "same")))


def _alignment(before: np.ndarray, after: np.ndarray) -> dict:
    x, y = _envelope(before), _envelope(after)

    def lag(a, b):
        a, b = a - a.mean(), b - b.mean()
        corr = signal.correlate(b, a, mode="full") / max(1e-12, np.linalg.norm(a)*np.linalg.norm(b))
        window = corr[len(a)-1-100:len(a)+100]
        return int(np.argmax(window)) - 100, float(window.max())

    shift, score = lag(x, y)
    windows = [lag(x[i:i+10000], y[i:i+10000]) for i in range(0, len(x)-9999, 10000)]
    good = [k for k, r in windows if r >= 0.6]
    return {"shift_ms": shift, "correlation": score, "windows_10s": len(windows),
            "windows_r_ge_0.6": len(good), "max_abs_ms_r_ge_0.6": max(map(abs, good), default=None)}


def _melody(data: dict, before: np.ndarray, after: np.ndarray, steps: int) -> dict:
    check(data == analyse(before), "旋律提示与原始人声分析不一致")
    t, m = np.asarray(data["curve"]).T
    check(t[0] >= 0 and t[-1] < data["duration"] and (np.diff(t) > 0).all(), "曲线时间越界")
    check(np.isfinite(m).all() and (m > 0).all() and (m < 128).all(), "音高越界")
    end = 0.
    for note in data["notes"]:
        check(end <= note["start"] < note["end"] <= data["duration"], "音符越界或重叠")
        check(type(note["midi"]) is int and 0 <= note["midi"] <= 127, "MIDI 非法")
        end = note["end"]
    shifted = dict(analyse(after)["curve"])
    offsets = [shifted[time] - value for time, value in data["curve"] if time in shifted]
    errors = abs(np.asarray(offsets)-steps) * 100
    check(len(offsets) > len(t)*0.7 and abs(float(np.median(offsets))-steps) < 0.05,
          "变调人声基频偏移或同帧可测数据不足")
    return {"notes": len(data["notes"]), "points": len(t), "voiced_seconds": len(t)*0.01,
            "matched_points": len(offsets), "median_shift_semitones": float(np.median(offsets)),
            "median_abs_error_cents": float(np.median(errors)),
            "p95_abs_error_cents": float(np.percentile(errors, 95)),
            "within_50_cents_ratio": float(np.mean(errors <= 50))}


def measure(folder: Path, source: Path, ffmpeg: str, steps: int) -> dict:
    reference = _source(source, ffmpeg)
    n = reference["frames"]
    separation = json.loads((folder / "separation.json").read_text(encoding="utf-8"))
    check(n == separation["frames"] and separation["sample_rate"] == RATE and separation["channels"] == 2
          and all(separation["source"][k] == reference[k] for k in ["sha256", "decoded_f32le_sha256"]),
          "原件音轨与分离记录不符")
    render = folder / "pitch" / str(steps)
    paths, identity = inputs(folder, n, steps)
    local(render.parent)
    manifest, snapshot = _existing(render)
    check(_valid(render, manifest, snapshot, identity), "渲染版本、分轨、调号或校验记录不符")
    if "harmony_sha256" in identity:
        check_reconstruction(folder)
    data = json.loads((folder / "melody.json").read_text(encoding="utf-8"))
    result = {"version": 1, "source": reference, "sample_rate": RATE, "channels": 2,
              "render": manifest, "tracks": {}, "melody_sha256": sha256(folder / "melody.json")}
    tracks = {}
    for name, path in paths.items():
        before, after = read_stereo(path, n), read_stereo(render / name, n)
        tracks[name] = after
        alignment = _alignment(before, after)
        check(abs(alignment["shift_ms"]) <= 5 and alignment["correlation"] > 0.6, f"对齐异常 {alignment}")
        result["tracks"][name] = {"frames": len(after), "format": sf.info(render / name).subtype,
                                  "sample_peak": float(np.abs(after).max()),
                                  "alignment": alignment}
    del before, after
    measured = peaks4(tracks)
    check(max(measured.values()) <= CEILING, "余量不足")
    for key, value in measured.items():
        check(abs(manifest["peaks_4x"][key]-value) < 1e-5, "峰值与记录不一致")
    result["peaks_4x"] = measured
    for name, item in result["tracks"].items():
        item["peak_4x"] = measured[name]
    vocals = tracks.get("vocals.wav")
    if vocals is None:
        vocals = tracks["lead.wav"] + tracks["backing.wav"]
    result["melody"] = _melody(data, read_stereo(folder/"vocals.wav", n), vocals, steps)
    mix = tracks["instrumental.wav"] + vocals
    peak = measured["sum"]
    result["sum"] = {"sample_peak": float(np.abs(mix).max()), "peak_4x": peak,
                     "peak_4x_dbfs": 20*math.log10(peak)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--semitones", default=-3, type=int)
    args = parser.parse_args()
    report = measure(args.dir, args.source, args.ffmpeg, args.semitones)
    print(json.dumps({k: report[k] for k in ("tracks", "sum", "melody")}), flush=True)
    report["synthetic"] = synthetic()
    atomic_json(args.dir / "dsp_report.json", report)
    print("OK", args.dir / "dsp_report.json")
