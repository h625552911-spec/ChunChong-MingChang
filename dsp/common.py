"""Input invariants and atomic writes shared by the offline commands."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

import numpy as np
import soundfile as sf


RATE = 48_000
STEMS = ("instrumental.wav", "vocals.wav")
WORK = Path(__file__).resolve().parents[1] / "work" / "dsp"
TEST_WORK = WORK.parent / "r5" / "dsp"


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def atomic_json(path: Path, data: dict) -> None:
    temp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                       suffix=".tmp", delete=False, mode="w", encoding="utf-8")
    try:
        with temp:
            json.dump(data, temp, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def inspect_wav(path: Path, expected: int | None = None) -> int:
    if not path.is_file():
        raise FileNotFoundError(f"找不到输入文件 {path}")
    info = sf.info(path)
    if (info.format not in {"WAV", "WAVEX", "RF64"} or info.subtype not in {"PCM_24", "FLOAT"}
            or info.samplerate != RATE or info.channels != 2):
        raise ValueError(f"{path} 须为 48 kHz 立体声 PCM24 或 float32 WAV，实际为 "
                         f"{info.format} {info.subtype} {info.samplerate} Hz {info.channels} ch")
    if info.frames <= 0 or (expected is not None and expected != info.frames):
        raise ValueError(f"{path} 帧数错误，实际 {info.frames}，期望 {expected or '正数'}")
    return info.frames


def read_stereo(path: Path, expected: int | None = None) -> np.ndarray:
    n = inspect_wav(path, expected)
    audio, fs = sf.read(path, dtype="float32", always_2d=True)
    if audio.shape != (n, 2) or fs != RATE or not np.isfinite(audio).all():
        raise ValueError(f"{path} 解码长度不符或含非有限采样值")
    return audio
