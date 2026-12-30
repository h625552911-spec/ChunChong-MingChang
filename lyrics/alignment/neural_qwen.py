"""Local Qwen3 ForcedAligner. Only the 5000-way time classifier is used."""
import hashlib
import math
import os
from pathlib import Path
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models/alignment"
WORK = ROOT / "work/r7/neural"
LANGUAGES = frozenset("auto zh yue en ja ko fr de it pt ru es".split())
ASSETS = {
    "model.safetensors": "47831d0e82f96b20e9034dba01a075ee06436654719f6a68289e49f1b65ce0e7",
    "config.json": "d616c65d46c4b90bdc651b0a0963ea932732241140f337f9bb6b0335a9c8ef09",
    "preprocessor_config.json": "45e120a4eda2c20c5d7f2ea9354e63536bf35e27aa573fb7cdf78017b378770d",
    "tokenizer_config.json": "3ab80063f8511deb9566e6ad438d17b7a6277fcffd52d92854112f19d36bd81c",
    "merges.txt": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    "vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    "chat_template.json": "75a8cfca24f00de72d796fbfed6858fc9614ef3dabd8696684cc3bc03a9c58ff",
}


def configure():
    for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY",
                "HF_HUB_DISABLE_PROGRESS_BARS", "TORCH_FORCE_WEIGHTS_ONLY_LOAD"):
        os.environ[key] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    for key, name in {"TEMP": "tmp", "TMP": "tmp", "HF_HOME": "hf", "TORCH_HOME": "torch",
                      "NUMBA_CACHE_DIR": "numba", "CUDA_CACHE_PATH": "cuda",
                      "TORCHINDUCTOR_CACHE_DIR": "inductor", "TRITON_CACHE_DIR": "triton",
                      "MPLCONFIGDIR": "mpl", "XDG_CACHE_HOME": "cache"}.items():
        directory = WORK / "_runtime" / name
        directory.mkdir(exist_ok=True, parents=True)
        os.environ[key] = str(directory)


def verify_assets():
    for name, expected in ASSETS.items():
        path = MODELS / name
        if not path.is_file() or path.resolve().parent != MODELS.resolve():
            raise FileNotFoundError(f"缺少本地强制对齐资源 {name}")
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                raise RuntimeError(f"强制对齐资源校验失败 {name}")


def load_audio(path):
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    with sf.SoundFile(str(Path(path))) as f:
        if f.format not in ("WAV", "WAVEX", "RF64") or f.channels not in (1, 2):
            raise ValueError("强制对齐需要单声道或双声道 WAV")
        if f.frames > f.samplerate * 300:
            raise ValueError("Qwen3 强制对齐上限为 300 秒，请使用分段或声学方案")
        if f.frames <= 0:
            raise ValueError("强制对齐输入为空")
        sr, n = f.samplerate, f.frames
        x = f.read(dtype="float32", always_2d=True)
    if len(x) != n or not np.isfinite(x).all():
        raise ValueError("WAV 样点不完整或包含非有限值")
    mono = x.mean(axis=1)
    if sr != 16000:
        d = math.gcd(sr, 16000)
        mono = resample_poly(mono, 16000//d, sr//d, window=("kaiser", 8.6))
    if len(mono) < 400:
        raise ValueError("音频过短，无法计算对齐特征")
    peak = float(np.max(np.abs(mono)))
    if not math.isfinite(peak) or peak < 1.e-7:
        raise ValueError("音频无可用信号，无法强制对齐")
    return np.ascontiguousarray(mono / max(1., peak), dtype="f4"), n/sr


def han(ch):
    return (0x3400 <= ord(ch) <= 0x9fff or 0xf900 <= ord(ch) <= 0xfaff or
            0x20000 <= ord(ch) <= 0x2fa1f or 0x30000 <= ord(ch) <= 0x323af)


def units(lines, language):
    # Retain the original row boundaries, including punctuation-only rows.
    # The checkpoint takes word units without a language prompt.
    korean = None
    words, rows = [], []
    for line in lines:
        kind = language
        if kind == "auto":
            if any("\u3040" <= c <= "\u30ff" or "\uff66" <= c <= "\uff9f" for c in line):
                kind = "ja"
            elif any("\uac00" <= c <= "\ud7af" for c in line):
                kind = "ko"
        if kind == "ja":
            import nagisa
            items = nagisa.tagging(line).words
        elif kind == "ko":
            if korean is None:
                import qwen_alignment_core
                from soynlp.tokenizer import LTokenizer
                filename = Path(qwen_alignment_core.__file__).with_name("korean_dict_jieba.dict")
                scores = {s.split()[0]: 1. for s in filename.read_text("utf8").splitlines() if s.strip()}
                korean = LTokenizer(scores=scores)
            items = korean.tokenize(line)
        else:
            items = line.split()
        start = len(words)
        for item in items:
            cleaned = "".join(ch for ch in item if unicodedata.category(ch)[0] in "LN" or ch == "'")
            if not cleaned.strip("'"):
                continue
            if kind in ("ja", "ko"):
                words.append(cleaned)
            else:
                i = 0
                for j, ch in enumerate(cleaned):
                    if han(ch):
                        if i < j:
                            words.append(cleaned[i:j])
                        words.append(ch)
                        i = j + 1
                if i < len(cleaned):
                    words.append(cleaned[i:])
        rows.append((start, len(words)))
    return words, rows


def _windowed_audio(net):
    """Honor the encoder's segment boundaries on PyTorch SDPA as on FA2.

    The 0.0.6 backend passes cu_seqlens, which plain SDPA ignores. Use the
    encoder's own mask builder for all audio layers sharing these boundaries.
    """
    tower = net.thinker.audio_tower
    mask = None

    def inject(layer, args, kwargs):
        nonlocal mask
        if mask is None:
            mask = tower._prepare_attention_mask(args[0], args[1])
        kwargs["attention_mask"] = mask
        return args, kwargs

    return [layer.register_forward_pre_hook(inject, with_kwargs=True) for layer in tower.layers]


def load_backend():
    verify_assets()
    import torch
    from qwen_alignment_core import Qwen3ASRForConditionalGeneration, Qwen3ASRProcessor
    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("本地 Qwen3 强制对齐需要支持 BF16 的 CUDA 环境")
    torch.set_num_threads(4)
    torch.cuda.set_per_process_memory_fraction(min(.8, 7 * 1024**3 /
                                                  torch.cuda.get_device_properties(0).total_memory), 0)
    processor = Qwen3ASRProcessor.from_pretrained(str(MODELS), local_files_only=True,
                                                  fix_mistral_regex=True)
    net, info = Qwen3ASRForConditionalGeneration.from_pretrained(
        str(MODELS), local_files_only=True, use_safetensors=True, dtype=torch.bfloat16,
        attn_implementation="sdpa", output_loading_info=True)
    cfg = net.config
    if (any(info.values()) or cfg.thinker_config.model_type != "qwen3_forced_aligner"
            or net.thinker.lm_head.out_features != 5000 or cfg.timestamp_segment_time != 80):
        raise RuntimeError("本地强制对齐检查点与时间分类头不匹配")
    # Only the independent front-end convolutions are batched. Preserve the
    # full attention context while bounding their BF16 working set on long WAVs.
    tower = net.thinker.audio_tower
    tower.conv_chunksize = min(tower.conv_chunksize, 32)
    return processor, net.eval().to("cuda:0")


def predict(backend, mono, words):
    """Return measured token bins and peaks. Never decode or generate text."""
    import torch
    processor, net = backend
    if len(mono) > 16000 * 300:
        raise ValueError("强制对齐单次输入超过 300 秒")
    prompt = "<|audio_start|><|audio_pad|><|audio_end|>" + "".join(
        word + "<timestamp><timestamp>" for word in words)
    inputs = processor(text=[prompt], audio=[mono], return_tensors="pt", padding=True)
    if inputs["input_ids"].shape[1] > 8192:
        raise ValueError("强制对齐输入超过模型 8192 token 上限，请分段")
    if int(inputs["feature_attention_mask"].sum()) < len(mono)//160 - 1:
        raise RuntimeError("强制对齐音频被截断")
    with torch.inference_mode():
        inputs = inputs.to("cuda:0").to(torch.bfloat16)
        mask = inputs["input_ids"][0] == net.config.timestamp_token_id
        if int(mask.sum()) != 2 * len(words):
            raise RuntimeError("强制对齐时间标记数目不符")
        hooks = _windowed_audio(net)
        try:
            logits = net.thinker(**inputs, use_cache=False).logits[0, mask].float()
        finally:
            for hook in hooks:
                hook.remove()
        if not torch.isfinite(logits).all():
            raise RuntimeError("强制对齐模型返回了无效数值")
        peaks, bins = logits.softmax(-1).max(-1)
    return bins.reshape(-1, 2).cpu().numpy(), peaks.reshape(-1, 2).cpu().numpy()
