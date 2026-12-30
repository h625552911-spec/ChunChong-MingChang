"""Validate a Kim pair and publish an independently verifiable harmony directory."""
import hashlib
import json
import math
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
from scipy.io import wavfile

from ..kim_spec import ROOT, MODEL as KIM, inference_settings
from ..runtime import gpu_lock
from .levels import playback

RATE = 48000
ASSETS = ROOT / "models/harmony"
BASE = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956"
WEIGHT = ASSETS / (BASE + ".ckpt")
CONFIG = ASSETS / (BASE + "_config.yaml")
MODEL_SHA = "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813"
CONFIG_SHA = "b35077d94861f068097cce1a5e54633c055e7dcc2613eade4e4dc7c7c9c3f48b"
MODEL = {"id": "mel-band-roformer-karaoke-aufr33-viperx-10.1956",
         "name": "Mel-Band RoFormer Karaoke SDR 10.1956", "authors": ["aufr33", "viperx"],
         "file": WEIGHT.name, "sha256": MODEL_SHA, "config_file": CONFIG.name,
         "config_sha256": CONFIG_SHA, "target": "lead", "input": "Kim vocals",
         "url": "https://huggingface.co/nomadkaraoke/public_uvr_models/resolve/"
                "f47f33a33c05035e6829432e3063c2e37a99263f/" + WEIGHT.name,
         "config_url": "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/" + CONFIG.name,
         "license": "No specific redistribution grant identified for checkpoint/config. Local use.",
         "code_license": "MIT, separation/round2/_roformer/LICENSE"}
OUTPUTS = ("lead", "backing")
FILES = {"lead.wav", "backing.wav", "report.json"}
PIPELINE = "karaoke-kim-fp32-4x-k19.9-v1"


def log(text):
    print(text, file=sys.stderr, flush=True)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def direct(path):
    try:
        s = path.lstat()
    except FileNotFoundError:
        return path
    require((stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)) and not
            (getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
            f"拒绝链接或重解析点 {path}")
    return path


def sha(path):
    require(direct(path).is_file(), f"缺少文件 {path}")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(direct(path).read_bytes())


def wav(path, n):
    sr, x = wavfile.read(direct(path))
    require(sr == RATE and x.dtype == np.float32 and x.shape == (n, 2) and
            np.isfinite(x).all(), f"无效音轨 {path}")
    return x


def sources(folder):
    marker = folder / "separation.json"
    digest = sha(marker)
    m = read(marker)
    n = m["frames"]
    require(type(n) is int and n > 0 and m["schema_version"] == 1 and m["model"] == KIM
            and (m["sample_rate"], m["channels"], m["format"]) == (RATE, 2, "float32")
            and m["inference"] == inference_settings(n), "需要未经增益处理的原调 Kim 分轨")
    src = m["source"]
    for key in ("sha256", "decoded_f32le_sha256"):
        require(isinstance(src[key], str) and len(src[key]) == 64 and
                len(bytes.fromhex(src[key])) == 32, "Kim 来源记录不完整")
    values = {}
    for name in ("instrumental", "vocals"):
        item = m["stems"][name]
        path = folder / (name + ".wav")
        require(item["file"] == path.name and item["frames"] == n and sha(path) == item["sha256"],
                f"Kim 输入或标记已变化 {name}")
        values[name] = wav(path, n)
    v, inst = values["vocals"], values["instrumental"]
    original = direct(folder / "original.wav")
    if original.exists():
        x = wav(original, n)
        require(hashlib.sha256(x).hexdigest() == src["decoded_f32le_sha256"], "原曲 PCM 不符")
        if "original" in m:
            require(sha(original) == m["original"]["sha256"], "原曲文件不符")
        for a in range(0, n, RATE*10):
            sl = slice(a, a+RATE*10)
            require(np.max(np.abs(v[sl].astype("f8") + inst[sl] - x[sl])) <= 1e-6,
                    "Kim 双轨与原曲不匹配")
    identity = {"file": "vocals.wav", "frames": n, "sha256": m["stems"]["vocals"]["sha256"],
                "instrumental_sha256": m["stems"]["instrumental"]["sha256"],
                "separation_json_sha256": digest, "kim_sha256": KIM["sha256"],
                "source_sha256": src["sha256"], "decoded_f32le_sha256": src["decoded_f32le_sha256"]}
    return identity, inst, v


def unchanged(folder, identity):
    for filename, key in (("separation.json", "separation_json_sha256"), ("vocals.wav", "sha256"),
                          ("instrumental.wav", "instrumental_sha256")):
        require(sha(folder / filename) == identity[key], f"处理期间输入已改变 {filename}")


def settings(n):
    return {"chunk_samples_44100": 352800, "batch": 1, "overlap_factor": 4,
            "windows": (n + 95999)//96000 + 3, "padding": "reflect",
            "fade": "periodic Hann, f64 sum/weight", "precision": "float32 highest",
            "resample": "scipy polyphase Kaiser beta=12, 15361 taps",
            "normalized": False, "gain_db": 0, "limited": False, "semitones": 0}


def manifest_hash(record):
    data = {k: v for k, v in record.items() if k != "manifest_sha256"}
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf8")).hexdigest()


def validate_outputs(folder, v, expected=None):
    result = {}
    tracks = []
    for name in OUTPUTS:
        path = folder / (name + ".wav")
        checksum = sha(path)
        if expected is not None:
            require(checksum == expected[name]["sha256"], f"和声音轨哈希不匹配 {name}")
        x = wav(path, len(v))
        result[name] = {"file": path.name, "frames": len(v), "sha256": checksum,
                        "peak": float(np.max(np.abs(x))),
                        "rms": float(np.sqrt(np.mean(x*x, dtype="f8")))}
        tracks.append(x)
    lead, backing = tracks
    peak = power = 0.
    for i in range(0, len(v), RATE*10):
        s = slice(i, i+RATE*10)
        require(np.array_equal(v[s] - lead[s], backing[s]), "和声与 Kim 残差不匹配")
        diff = lead[s].astype("f8") + backing[s] - v[s]
        peak = max(peak, float(np.max(np.abs(diff))))
        power += float(np.sum(diff*diff))
    require(peak <= 1e-6 * max(1., float(np.max(np.abs(v)))), "重加误差超限")
    return tracks, result, {"peak": peak, "rms": math.sqrt(power / v.size)}


def cached(folder, identity, vocals):
    try:
        m = read(folder / "report.json")
        gain = m["playback_gain"]
        if not (m["manifest_sha256"] == manifest_hash(m) and m["schema_version"] == 1
                and m["pipeline"] == PIPELINE and m["model"] == MODEL and m["input"] == identity
                and m["model_sha256"] == MODEL_SHA and m["config_sha256"] == CONFIG_SHA
                and m["inference"] == settings(len(vocals)) and m["weights_only"]
                and m["strict_match_keys"] == 684 and type(gain) in (float, int) and 0 < gain <= 1
                and gain == 10 ** (m["playback"]["gain_db"] / 20)
                and len(m["playback"]["peak4"]) == 7
                and max(m["playback"]["peak4"].values()) * gain <= 10 ** (-1/20)
                and (m["frames"], m["sample_rate"], m["channels"], m["format"]) ==
                (len(vocals), RATE, 2, "float32")):
            return False
        _, stems, error = validate_outputs(folder, vocals, m["stems"])
        return stems == m["stems"] and error == m["reconstruction_residual"]
    except (ValueError, TypeError, OSError, AttributeError, KeyError, EOFError, OverflowError,
            IndexError, RecursionError):
        return False


def check_destination(path):
    if direct(path).exists():
        require(path.is_dir(), "和声输出路径冲突")
        for item in path.iterdir():
            require(item.name in FILES and direct(item).is_file(), f"和声目录存在其他资料 {item}")


def commit(stage, target):
    check_destination(target)
    # Keep the old tree outside TemporaryDirectory so that a failed rollback
    # (e.g. a Windows sharing violation) cannot discard the last good copy.
    previous = stage.parent.with_name(stage.parent.name + "-previous")
    had_old = target.exists()
    if had_old:
        require(not direct(previous).exists(), "回退目录冲突")
        target.rename(previous)
    try:
        stage.rename(target)
    except BaseException:
        if had_old:
            try:
                previous.rename(target)
            except OSError as exc:
                raise RuntimeError(f"旧和声目录回退受阻，完整副本保留于 {previous}") from exc
        raise
    if had_old:
        try:
            check_destination(previous)
            for name in FILES:
                (previous / name).unlink(missing_ok=True)
            previous.rmdir()
        except (OSError, ValueError):
            log(f"已发布新结果，旧缓存仍被占用 {previous}")


def run(folder):
    folder = direct(Path(folder)).resolve(strict=True)
    require(folder.is_dir(), "歌曲目录不存在")
    # A second caller must re-check the marker after the first finishes. This
    # lock also covers the CPU-only gain computation.
    key = hashlib.sha256(str(folder).casefold().encode()).hexdigest()
    lock = ROOT / "work/r5/harm" / f"writer-{key}.lock"
    with gpu_lock(lambda _: log("等待同一歌曲的和声处理完成"), path=lock):
        _run(folder)


def _run(folder):
    started = perf_counter()
    target = folder / "harmony"
    check_destination(target)
    identity, inst, v = sources(folder)
    require(sha(WEIGHT) == MODEL_SHA and sha(CONFIG) == CONFIG_SHA, "和声模型或配置校验失败")
    if cached(target, identity, v):
        unchanged(folder, identity)
        log("Verified harmony cache hit")
        return
    with TemporaryDirectory(dir=folder, prefix=".harmony-") as temp:
        stage = Path(temp) / "ready"
        stage.mkdir()
        with gpu_lock(log):
            from .network import separate
            lead, runtime = separate(v)
        wavfile.write(stage / "lead.wav", RATE, lead)
        wavfile.write(stage / "backing.wav", RATE, v - lead)
        tracks, stems, error = validate_outputs(stage, v)
        require(np.array_equal(lead, tracks[0]), "主唱写入回读不一致")
        del lead
        gain, meter = playback([inst, *tracks])
        report = {"schema_version": 1, "pipeline": PIPELINE, "frames": len(v), "sample_rate": RATE,
                  "channels": 2, "format": "float32", "duration_seconds": len(v)/RATE,
                  "model": MODEL, "model_sha256": MODEL_SHA, "config_sha256": CONFIG_SHA,
                  "weights_only": True, "strict_match_keys": 684, "input": identity, "stems": stems,
                  "runtime": runtime, "inference": settings(len(v)), "reconstruction_residual": error,
                  "playback_gain": gain, "playback": meter,
                  "elapsed_seconds": round(perf_counter() - started, 3)}
        report["manifest_sha256"] = manifest_hash(report)
        path = stage / "report.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                        encoding="utf8")
        require(read(path) == report, "和声报告回读失败")
        unchanged(folder, identity)
        commit(stage, target)
    log(f"Verified {len(v)} frames, playback_gain={gain:.9g}, {perf_counter()-started:.2f}s")
