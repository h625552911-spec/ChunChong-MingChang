"""Bind a pitch render to the original song files, harmony report and vocal register."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import stat

import numpy as np
import soundfile as sf

from .common import RATE, STEMS, inspect_wav, sha256


PRESET = "signalsmith-stretch-1.4.0-karaoke-v1"
HARMONY_MODEL = "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813"
TRIO = ("instrumental.wav", "lead.wav", "backing.wav")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def local(path):
    """Refuse indirect files and directory junctions, including broken links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require(not stat.S_ISLNK(info.st_mode) and
            not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            f"不允许链接或重解析点 {path}")
    return True


def _document(path):
    require(local(path) and path.is_file(), f"缺少 {path}")
    raw = path.read_bytes()
    data = json.loads(raw)
    require(isinstance(data, dict), f"无效记录 {path}")
    if "manifest_sha256" in data:
        fields = {k:v for k,v in data.items() if k != "manifest_sha256"}
        payload = json.dumps(fields, sort_keys=True, separators=(",",":"), allow_nan=False)
        require(hashlib.sha256(payload.encode("utf8")).hexdigest() == data["manifest_sha256"],
                f"发布记录完整性校验失败 {path}")
    return data, hashlib.sha256(raw).hexdigest()


def register(path: Path, frames: int):
    """Median MIDI by note duration, nearest 10 Hz. Share the base across vocal stems."""
    hz, method, digest = 220, "default", None
    if local(path):
        doc, digest = _document(path)
        require(doc.get("version") == 1 and abs(doc["duration"] - frames/RATE) < 1e-5
                and isinstance(doc["notes"], list), "旋律版本或时长与原调音频不符")
        weights = {}
        last = 0.
        for note in doc["notes"]:
            start, end, midi = note["start"], note["end"], note["midi"]
            require(last <= start < end <= frames/RATE + 1e-6 and type(midi) is int
                    and 0 <= midi <= 127, "旋律音段异常")
            weights[midi] = weights.get(midi, 0.) + end-start
            last = end
        half = sum(weights.values()) / 2
        for midi in sorted(weights):
            half -= weights[midi]
            if half <= 0:
                hz = max(10, round(44 * 2**((midi-69)/12))*10)
                method = "duration-weighted-median-midi"
                break
    return {"formant_base_hz": hz, "formant_method": method, "melody_sha256": digest}


def _match_stems(report, files, frames):
    for name, digest in files.items():
        meta = report["stems"][Path(name).stem]
        require(meta["sha256"] == digest and meta.get("file", name) == name
                and meta.get("frames", frames) == frames, f"{name} 与原调报告不一致")


def _harmony(folder, frames, pair, sep, separation_sha):
    h = folder/"harmony"
    report, report_sha = _document(h/"report.json")
    info = report["input"]
    gain = report["playback_gain"]
    require(type(report["frames"]) is int and report["frames"] == frames and info.get("frames",frames) == frames
            and report.get("sample_rate", RATE) == RATE and report.get("channels",2) == 2
            and report.get("format","float32") == "float32"
            and report["model_sha256"] == HARMONY_MODEL
            and report.get("model",{}).get("sha256", HARMONY_MODEL) == HARMONY_MODEL
            and info["sha256"] == pair["vocals.wav"]
            and info["instrumental_sha256"] == pair["instrumental.wav"]
            and separation_sha and info["separation_json_sha256"] == separation_sha
            and type(gain) in (int,float) and 0 < gain <= 1, "和声报告与原调分轨、模型或增益不符")
    if "pipeline" in report:
        require("manifest_sha256" in report and report["pipeline"] == "karaoke-kim-fp32-4x-k19.9-v1"
                and info["kim_sha256"] == sep["model"]["sha256"]
                and info["source_sha256"] == sep["source"]["sha256"]
                and info["decoded_f32le_sha256"] == sep["source"]["decoded_f32le_sha256"],
                "和声处理版本或原曲来源不符")
    if "playback" in report:
        playback = report["playback"]
        require(math.isclose(10**(playback["gain_db"]/20), gain)
                and len(playback["peak4"]) == 7
                and all(0 <= p*gain <= 10**(-1/20)+1e-6 for p in playback["peak4"].values()),
                "和声原调播放增益记录异常")
    paths = {name:h/name for name in TRIO[1:]}
    for path in paths.values():
        require(local(path) and sf.info(path).subtype == "FLOAT", f"需要原调 float32 和声分轨 {path}")
        inspect_wav(path, frames)
    hashes = {name:sha256(p) for name,p in paths.items()}
    _match_stems(report, hashes, frames)
    return paths, hashes, report_sha


def inputs(folder: Path, frames: int, steps: int):
    paths = {name:folder/name for name in STEMS}
    try:
        for p in paths.values():
            require(local(p), f"缺少 {p}")
            inspect_wav(p, frames)
        pair = {name:sha256(p) for name,p in paths.items()}
        identity = dict(preset=PRESET, frames=frames, semitones=steps, sha256=pair,
                        **register(folder/"melody.json", frames))
        sep, sep_sha = {}, None
        if local(folder/"separation.json"):
            sep, sep_sha = _document(folder/"separation.json")
            require(sep["frames"] == frames, "分离记录帧数不符")
            _match_stems(sep, pair, frames)
            identity["separation_json_sha256"] = sep_sha
        if local(folder/"harmony"):
            extra, hashes, report_sha = _harmony(folder, frames, pair, sep, sep_sha)
            paths = {TRIO[0]:paths[TRIO[0]], **extra}
            identity.update(sha256={TRIO[0]:pair[TRIO[0]], **hashes}, harmony_sha256=report_sha)
        return paths, identity
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError(f"原调分离、和声或旋律记录无效 ({exc})") from exc


def check_reconstruction(folder):
    """Verify unscaled, time-aligned lead + backing before any new three-stem render."""
    with (sf.SoundFile(folder/"vocals.wav") as vocals,
          sf.SoundFile(folder/"harmony"/"lead.wav") as lead,
          sf.SoundFile(folder/"harmony"/"backing.wav") as backing):
        for a,b,c in zip(*(f.blocks(blocksize=131072, dtype="float32")
                           for f in (vocals,lead,backing)), strict=True):
            residual = float(np.max(np.abs(a-b-c)))
            require(math.isfinite(residual) and residual < 2e-6, "主唱加和声不能复原原调总人声")
