"""Karaoke pitch caches for two or three original stems. Public API: transpose()."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import numpy as np
import soundfile as sf

from .common import RATE, STEMS, atomic_json, inspect_wav, read_stereo, sha256
from .levels import CEILING, apply_gain, combinations, peak4
from .pitch_inputs import PRESET, TRIO, check_reconstruction, inputs, local, require

MANIFEST = "render.json"
OLD_PRESET = "r3-4.0.0-centre-voiceF-pad250-4x-minus1-v1"


def shift(x, semitones, formant_base_hz=0):
    # Lazy import keeps zero bypass and the independent melody command available.
    from .signalsmith import shift as process
    return process(x, semitones, formant_base_hz=formant_base_hz)


def _checksum(manifest):
    data = {k:v for k,v in manifest.items() if k != "manifest_data_sha256"}
    raw = json.dumps(data, sort_keys=True, separators=(",",":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def _existing(target):
    """Recognize only owned directories. Unknown contents must never be replaced."""
    if not local(target):
        return None, None
    require(target.is_dir(), f"缓存目标不是目录 {target}")
    entries = set()
    for path in target.iterdir():
        require(local(path) and path.is_file(), f"缓存含未识别的目录或链接 {path}")
        entries.add(path.name)
    if not entries:
        return {}, {}
    try:
        raw = (target/MANIFEST).read_bytes()
        old = json.loads(raw)
        source = old["input"]
        outputs = old["outputs"]
        names = set(outputs)
        require(source["preset"] in (OLD_PRESET, PRESET) and names in (set(STEMS),set(TRIO))
                and set(source["sha256"]) == names and entries <= names | {MANIFEST}
                and isinstance(outputs,dict) and all(isinstance(h,str) and len(h)==64
                for h in outputs.values()), f"未识别的缓存或额外文件，拒绝覆盖 {target}")
    except (OSError, KeyError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(f"无法确认缓存归属，保留原目录 {target}") from exc
    snapshot = {MANIFEST: hashlib.sha256(raw).hexdigest()}
    snapshot.update({name:sha256(target/name) for name in names & entries})
    return old, snapshot


def _valid(target, old, snapshot, identity):
    if not old or old.get("input") != identity:
        return False
    try:
        gain = old["gain_db"]
        peaks = old["peaks_4x"]
        names = tuple(identity["sha256"])
        if not (old["manifest_data_sha256"] == _checksum(old)
                and type(gain) in (float,int) and math.isfinite(gain) and gain <= 0
                and set(peaks) == set(combinations(names))
                and all(0 <= v <= CEILING for v in peaks.values())):
            return False
        for name in names:
            if snapshot.get(name) != old["outputs"][name]:
                return False
            inspect_wav(target/name, identity["frames"])
            if sf.info(target/name).subtype != "FLOAT":
                return False
        return True
    except (KeyError, OSError, ValueError, TypeError, sf.LibsndfileError):
        return False


def _publish(ready, target, snapshot):
    # Rename complete directories, including the manifest. Never mix generations
    # during a two-to-three-stem switch. A failed rollback leaves a visible backup
    # outside the temporary directory, so cleanup cannot destroy the old data.
    old, current = _existing(target)
    if current != snapshot:
        raise RuntimeError("生成期间缓存已变化，取消发布")
    if current is None:
        ready.rename(target)
        return
    saved = target.with_name(f".{target.name}.previous-{uuid4().hex}")
    os.replace(target, saved)
    try:
        require(_existing(saved)[1] == current, "发布期间缓存已变化")
        ready.rename(target)
    except BaseException:
        try:
            saved.rename(target)
        except OSError as exc:
            raise RuntimeError(f"无法恢复原缓存，完整旧目录保留在 {saved}") from exc
        raise
    # Retain a damaged generation for inspection. Only retire intact, explicitly
    # owned cache files, never recursively delete an unknown directory.
    if old and any(current.get(k) != v for k,v in old["outputs"].items()):
        return
    try:
        for name in current:
            (saved/name).unlink()
        saved.rmdir()
    except OSError:
        pass  # A player may still hold the previous generation open on Windows.


def _render(paths, identity, ready):
    n, steps = identity["frames"], identity["semitones"]
    tracks = {}
    for name, path in paths.items():
        base = 0 if name == "instrumental.wav" else identity["formant_base_hz"]
        y = shift(read_stereo(path,n), steps, formant_base_hz=base)
        require(isinstance(y, np.ndarray) and y.dtype == np.float32 and y.shape == (n,2)
                and np.isfinite(y).all(), f"Signalsmith 返回的 {name} 格式、长度或采样值异常")
        tracks[name] = y
    levels = apply_gain(tracks)
    outputs = {}
    for name, track in tracks.items():
        path = ready/name
        sf.write(path, track, RATE, subtype="FLOAT")
        require(np.array_equal(read_stereo(path,n),track), f"{name} 写入校验失败")
        outputs[name] = sha256(path)
    manifest = {"input":identity, "outputs":outputs, **levels}
    manifest["manifest_data_sha256"] = _checksum(manifest)
    atomic_json(ready/MANIFEST, manifest)
    return manifest


def transpose(folder: Path, steps: int) -> dict:
    if type(steps) is not int or not -6 <= steps <= 6:
        raise ValueError("半音数须为 -6 到 6 的整数")
    n = inspect_wav(folder/STEMS[0])
    inspect_wav(folder/STEMS[1], n)
    target = folder/"pitch"/str(steps) if steps else folder
    result = {"semitones":steps, "dir":str(target), "frames":n, "duration":n/RATE}
    if not steps:
        return {**result, "status":"bypass"}
    paths, identity = inputs(folder, n, steps)
    local(target.parent)
    old, snapshot = _existing(target)
    if _valid(target, old, snapshot, identity):
        return {**result, "status":"cached", "gain_db":old["gain_db"]}
    if "harmony_sha256" in identity:
        check_reconstruction(folder)
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{steps}.", dir=target.parent) as td:
        ready = Path(td)/"ready"
        ready.mkdir()
        manifest = _render(paths, identity, ready)
        if inputs(folder,n,steps)[1] != identity:
            raise RuntimeError("处理期间原始分轨或旋律记录变化，已取消发布")
        _publish(ready, target, snapshot)
    return {**result, "status":"rendered", "gain_db":manifest["gain_db"]}
