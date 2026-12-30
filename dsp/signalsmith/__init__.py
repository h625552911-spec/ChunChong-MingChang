"""Offline, stereo-linked 48 kHz pitch shift for 32-bit floating-point audio."""
from __future__ import annotations

import ctypes as ct
from functools import lru_cache
import hashlib
import math
from numbers import Integral, Real
from pathlib import Path

import numpy as np

__all__ = ["shift", "VERSION", "DLL_SHA256"]
VERSION = "signalsmith-1.4.0-time-3840-640-fir128-v1"
__version__ = VERSION
DLL_SHA256 = "76d11630c560c4c56970041fbd1d0bbfc88901465525e29566fd5a1f6c60209f"
_DLL = Path(__file__).resolve().with_name("time.dll")
_BLOCK, _HOP, _GUARD = 3840, 640, 96
# Upward ratios. Use exact reciprocals for downward steps. The 3-semitone
# fraction and FIR parameters are part of the listening-test reference.
_UP = ((1, 1), (11011, 10393), (12273, 10934), (10754, 9043),
       (6064, 4813), (6793, 5089), (19601, 13860))


@lru_cache(maxsize=1)
def _native():
    if hashlib.sha256(_DLL.read_bytes()).hexdigest() != DLL_SHA256:
        raise RuntimeError("Signalsmith time.dll 的 SHA-256 校验失败")
    # Absolute Unicode path, system-only dependency search. No PATH, working
    # directory, scheduling or process-wide DLL search changes.
    library = ct.CDLL(str(_DLL), winmode=0x00000800)
    process = library.stretch_time
    stereo = np.ctypeslib.ndpointer(dtype=np.float32, ndim=2, flags="C_CONTIGUOUS")
    process.argtypes = [stereo, stereo, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
                        ct.c_double, ct.c_double, ct.POINTER(ct.c_int)]
    process.restype = ct.c_int
    return process


@lru_cache(maxsize=2)
def _kernel(factor: int) -> np.ndarray:
    from scipy.signal import firwin
    h = firwin(128 * factor + 1, .965 / factor, window=("kaiser", 12.26))
    h.setflags(write=False)
    return h


def shift(x: np.ndarray, semitones: int, formant_base_hz: float = 0) -> np.ndarray:
    """Shift by an integer in [-6, 6] and return a separate (n, 2) float32 array.

    Input is 48 kHz stereo. A positive formant reference in Hz requests vocal
    envelope compensation. No normalization, gain, limiter or device I/O.
    """
    if isinstance(semitones, bool) or not isinstance(semitones, Integral) or not -6 <= semitones <= 6:
        raise ValueError("半音数须为 -6 到 6 的整数")
    if (isinstance(formant_base_hz, bool) or not isinstance(formant_base_hz, Real)
            or not 0 <= formant_base_hz < 24000 or not math.isfinite(formant_base_hz)):
        raise ValueError("共振峰参考频率须为 0 或低于 24000 Hz 的正数")
    if (not isinstance(x, np.ndarray) or x.dtype != np.float32 or x.ndim != 2
            or x.shape[1] != 2 or not np.isfinite(x).all()):
        raise ValueError("输入须为有限的 (n, 2) float32 双声道数组")
    n = len(x)
    step = int(semitones)
    if not step or not n:
        return np.array(x, copy=True, order="C")
    if n > 700_000_000:
        raise ValueError("音频超出本地处理器的帧数范围")
    p, q = _UP[abs(step)]
    if step < 0:
        p, q = q, p
    m = (n * p + q - 1) // q + _GUARD
    process = _native()
    from scipy.signal import resample_poly
    stretched = np.full((m, 2), np.nan, dtype=np.float32)
    latency = (ct.c_int * 2)()
    status = process(np.require(x, requirements=["C", "A"]), stretched, n, m,
                     _BLOCK, _HOP, p / q, float(formant_base_hz), latency)
    if status or tuple(latency) != (1920, 1920) or not np.isfinite(stretched).all():
        raise RuntimeError(f"Signalsmith 伸缩失败，状态 {status}，延迟 {tuple(latency)}")
    y = resample_poly(stretched, q, p, axis=0, window=_kernel(max(p, q)))[:n].astype(np.float32)
    if y.shape != x.shape or not np.isfinite(y).all():
        raise RuntimeError("Signalsmith 重采样结果长度或数值异常")
    return y
