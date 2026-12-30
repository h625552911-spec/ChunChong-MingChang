"""Kim Mel-Band RoFormer inference. Import only after acquiring the GPU lock."""
import gc
from time import perf_counter
import warnings

import numpy as np
from scipy import signal
import torch
import yaml

from .kim_spec import MODEL, CONFIG, WEIGHTS, inference_settings
from .round2._roformer.mel_band_roformer import MelBandRoformer
from .round2.gpu import Board


GIB = 1024 ** 3
BLOCK = MODEL["chunk_samples_44100"]
OVERLAP = MODEL["overlap_factor"]
STEP = BLOCK // OVERLAP


def resample(audio, up, down):
    scale = max(up, down)
    taps = signal.firwin(96*scale + 1, 1/scale, window=("kaiser", 12)).astype("f4")
    return signal.resample_poly(audio, up, down, axis=0, window=taps)


def load_model():
    config = yaml.safe_load(CONFIG.read_text(encoding="utf8").replace("!!python/tuple", ""))
    params = {k: tuple(v) if isinstance(v, list) else v for k, v in config["model"].items()}
    if (config["audio"]["sample_rate"] != MODEL["sample_rate"] or
            config["audio"]["chunk_size"] != BLOCK or not params["stereo"] or
            params["num_stems"] != 1 or config["training"]["target_instrument"].lower() != "vocals"):
        raise ValueError("Unexpected Kim model configuration")
    if torch.serialization.get_unsafe_globals_in_checkpoint(WEIGHTS):
        raise ValueError("Unexpected objects in Kim checkpoint")
    state = torch.load(WEIGHTS, weights_only=True, map_location="cpu", mmap=True)
    # Upstream probes the number of FFT bins on random CPU data at construction.
    # The real forward pass explicitly supplies a Hann window.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "A window was not provided.*", UserWarning)
        net = MelBandRoformer(**params)
    net.load_state_dict(state, strict=True)
    return net.requires_grad_(False).eval().to("cuda"), len(state)


@torch.inference_mode()
def predict(model, audio, log):
    margin = BLOCK - STEP
    count = (len(audio) + STEP - 1) // STEP + OVERLAP - 1
    padded = np.pad(audio, ((margin, count*STEP - len(audio)), (0, 0)), mode="reflect")
    window = signal.windows.hann(BLOCK, sym=False).astype("f4")[:, None]
    total = np.zeros_like(padded)
    weight = np.zeros((len(padded), 1), dtype="f4")
    for index in range(count):
        sl = slice(index*STEP, index*STEP + BLOCK)
        batch = torch.from_numpy(np.ascontiguousarray(padded[sl].T)).unsqueeze(0).cuda()
        part = model(batch)[0].float().cpu().numpy().T
        if part.shape != (BLOCK, 2) or not np.isfinite(part).all():
            raise ValueError("Invalid Kim output")
        total[sl] += part * window
        weight[sl] += window
        if index == 0 or (index + 1) % 20 == 0 or index + 1 == count:
            log(f"Kim Mel-Band RoFormer: {index + 1}/{count} windows, "
                f"{torch.cuda.max_memory_reserved()/GIB:.2f} GiB peak reserved")
    crop = slice(margin, margin + len(audio))
    if np.max(np.abs(weight[crop] - OVERLAP/2)) >= 1e-5:
        raise ValueError("Incomplete overlap coverage")
    return total[crop] / weight[crop], count


def separate(mix, log):
    if not torch.cuda.is_available():
        raise RuntimeError("Kim Mel-Band RoFormer 需要可用的 NVIDIA CUDA 显卡，请检查驱动和 .venv-r2。")
    started = perf_counter()
    torch.set_num_threads(4)
    torch.set_float32_matmul_precision("highest")
    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(.84, 7.5*GIB/total))
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    with Board() as board:
        model, keys = load_model()
        torch.cuda.synchronize()
        loaded = perf_counter()
        audio = resample(mix, 147, 160)
        before = perf_counter()
        try:
            out, count = predict(model, audio, log)
            torch.cuda.synchronize()
        finally:
            del model
            torch.cuda.empty_cache()
        finished = perf_counter()
        vocals = resample(out, 160, 147)[:len(mix)]
        if vocals.shape != mix.shape or not np.isfinite(vocals).all():
            raise ValueError("Wrong sample count or non-finite vocal stem")
        alloc = torch.cuda.max_memory_allocated()
        reserved = torch.cuda.max_memory_reserved()
    runtime = {"provider": "PyTorch CUDA", "reused": False, "gpu": torch.cuda.get_device_name(0),
               "torch": str(torch.__version__), "cuda": torch.version.cuda, "weights_only": True,
               "strict_match_keys": keys, "max_allocated_bytes": alloc, "max_reserved_bytes": reserved,
               "load_sec": round(loaded-started, 3), "forward_loop_sec": round(finished-before, 3),
               "inference_seconds": round(finished-before, 3),
               "total_sec": round(perf_counter()-started, 3), **board.stats()}
    inference = inference_settings(len(mix))
    if count != inference["windows"]:
        raise RuntimeError("Kim window count mismatch")
    return vocals, runtime, inference
