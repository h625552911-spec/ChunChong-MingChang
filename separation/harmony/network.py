"""CUDA-only model code. Imported under the same exclusive GPU lock as Kim."""
import os
import platform
from time import perf_counter
import warnings

import numpy as np
import scipy
from scipy import signal
import torch
import yaml

from ..kim import resample
from ..round2._roformer.mel_band_roformer import MelBandRoformer
from ..round2.gpu import Board
from .production import CONFIG, CONFIG_SHA, WEIGHT, MODEL_SHA, log, require, settings, sha

GIB = 1024**3
LIMIT = 6 * GIB
BLOCK = 352800
STEP = BLOCK // 4


def load():
    require(sha(WEIGHT) == MODEL_SHA and sha(CONFIG) == CONFIG_SHA, "和声模型或配置校验失败")
    cfg = yaml.safe_load(CONFIG.read_text("utf8").replace("!!python/tuple", ""))
    params = {k: tuple(v) if isinstance(v, list) else v for k, v in cfg["model"].items()}
    require(cfg["audio"]["chunk_size"] == BLOCK and cfg["inference"]["num_overlap"] == 4 and
            params["sample_rate"] == 44100 and params["stereo"] and params["num_stems"] == 1 and
            cfg["training"]["target_instrument"] == "Vocals", "模型配置不符")
    require(not torch.serialization.get_unsafe_globals_in_checkpoint(WEIGHT), "检查点含未授权对象")
    state = torch.load(WEIGHT, weights_only=True, map_location="cpu", mmap=True)
    require(len(state) == 684, "模型参数数量不符")
    # Only the constructor's FFT shape probe omits a window. Audio uses Hann.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "A window was not provided.*", UserWarning)
        net = MelBandRoformer(**params)
    net.load_state_dict(state, strict=True)
    return net.requires_grad_(False).eval().cuda()


@torch.inference_mode()
def predict(net, audio, windows):
    margin = BLOCK - STEP
    padded = np.pad(audio, ((margin, windows * STEP - len(audio)), (0, 0)), mode="reflect")
    taper = signal.windows.hann(BLOCK, sym=False)[:, None]
    denom = taper.reshape(4, STEP, 1)[::-1].sum(axis=0)
    require(np.max(np.abs(denom - 2)) < 1.e-9, "重叠窗权重异常")
    # The first hop is final after four windows. Bound the f64 accumulator to 8 seconds.
    acc = np.zeros((BLOCK, 2), dtype="f8")
    out = np.empty_like(audio)
    for i in range(windows):
        offset = i * STEP
        part = np.ascontiguousarray(padded[offset:offset+BLOCK].T)
        batch = torch.from_numpy(part).unsqueeze(0).cuda()
        lead = net(batch)[0].float().cpu().numpy().T
        require(lead.shape == (BLOCK, 2) and np.isfinite(lead).all(), "模型输出异常")
        acc += lead * taper
        if offset >= margin:
            a = offset - margin
            n = min(STEP, len(audio)-a)
            out[a:a+n] = acc[:n] / denom[:n]
        acc[:-STEP] = acc[STEP:]
        acc[-STEP:] = 0.
        if i == 0 or (i+1) % 20 == 0 or i+1 == windows:
            log(f"Karaoke {i+1}/{windows} windows, "
                f"{torch.cuda.max_memory_reserved()/GIB:.2f} GiB peak reserved")
    require(a + n == len(out), "和声重叠窗覆盖不完整")
    return out


def separate(vocals):
    require(os.getenv("SEPARATION_DEVICE", "auto").lower() in ("cuda", "auto")
            and torch.cuda.is_available(), "和声推理需要 CUDA 显卡及 .venv-r2 环境")
    start = perf_counter()
    torch.set_num_threads(4)
    torch.set_float32_matmul_precision("highest")
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(.75, LIMIT / total))
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    with Board() as board:
        net = load()
        try:
            x = resample(vocals, 147, 160)
            windows = settings(len(vocals))["windows"]
            require((len(x) + STEP - 1)//STEP + 3 == windows, "重采样长度不符")
            torch.cuda.synchronize()
            before = perf_counter()
            y = predict(net, x, windows)
            torch.cuda.synchronize()
            end = perf_counter()
        finally:
            del net
            torch.cuda.empty_cache()
        alloc = torch.cuda.max_memory_allocated()
        reserved = torch.cuda.max_memory_reserved()
    require(reserved <= LIMIT, "超过显存限制")
    lead = resample(y, 160, 147)[:len(vocals)]
    require(lead.shape == vocals.shape and lead.dtype == vocals.dtype and np.isfinite(lead).all(),
            "和声长度或采样值异常")
    return lead, {"provider": "PyTorch CUDA", "reused": False, "torch": str(torch.__version__),
                  "cuda": torch.version.cuda, "gpu": torch.cuda.get_device_name(),
                  "numpy": np.__version__, "scipy": scipy.__version__, "python": platform.python_version(),
                  "max_allocated_bytes": alloc, "max_reserved_bytes": reserved,
                  "allocator_limit_bytes": LIMIT, "forward_loop_sec": round(end-before, 3),
                  "total_sec": round(perf_counter()-start, 3), **board.stats()}
