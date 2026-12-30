"""Synchronous import/export steps for the controller's single background worker."""
import json
from pathlib import Path

from lyrics.formats import parse
from . import lyric_jobs, lyrics_store
from .audio import RATE
from .library import MAX_UPLOAD, PITCH_ENGINE


# Includes room for a full 200k-character text encoded with JSON escapes.
MAX_OPTIONS = 3 * 1024**2
MAX_PREPARE = 4 + MAX_OPTIONS + MAX_UPLOAD


class BatchError(RuntimeError):
    """A stage-specific error safe to show without worker output or user data."""


def _keys(value, *, export):
    if (not isinstance(value, list) or len(value) > (13 if export else 12)
            or any(type(k) is not int or not -6 <= k <= 6 for k in value)):
        raise ValueError("调号须为 -6 至 +6 范围内的整数列表")
    if len(set(value)) != len(value):
        raise ValueError("请勿重复选择同一调号")
    if export and not value:
        raise ValueError("请至少选择一个导出调号")
    if not export and 0 in value:
        raise ValueError("原调已自动包含，请只提交非零的预制调号")
    return list(value)


def _lyrics(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.keys() - {"text", "format", "language"}:
        raise ValueError("歌词参数仅支持原文、格式和语言")
    text = value.get("text")
    fmt = value.get("format", "auto")
    language = value.get("language", "auto")
    if fmt not in ("auto", *lyrics_store.FORMATS) or language not in lyrics_store.LANGUAGES:
        raise ValueError("不支持的歌词格式或语言")
    if not isinstance(text, str) or not 0 < len(text) <= lyrics_store.MAX_TEXT or not text.strip():
        raise ValueError("请提供有效的歌词原文，或取消歌词选项")
    # Reject malformed files before ingest. Check actual duration again in
    # lyrics_store.prepare after the library has decoded and identified the song.
    try:
        parse(text, fmt=fmt)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ValueError("歌词内容或时间格式无效，请核对后再提交") from None
    return dict(text=text, format=fmt, language=language)


def validate_options(data):
    if not isinstance(data, dict) or data.keys() - {"harmony", "melody", "keys", "lyrics"}:
        raise ValueError("请提交有效的音频导入选项")
    harmony, melody = data.get("harmony", False), data.get("melody", True)
    if type(harmony) is not bool or type(melody) is not bool:
        raise ValueError("和声与旋律开关须为布尔值")
    return dict(harmony=harmony, melody=melody, keys=_keys(data.get("keys", []), export=False),
                lyrics=_lyrics(data.get("lyrics")))


def validate_export(data):
    if not isinstance(data, dict) or data.keys() - {"keys", "codec"}:
        raise ValueError("请提交有效的演唱文件导出选项")
    codec = data.get("codec", "opus")
    if codec not in ("opus", "flac"):
        raise ValueError("演唱文件仅支持 Opus 或 FLAC")
    return dict(keys=_keys(data.get("keys"), export=True), codec=codec)


def _read_exact(stream, size):
    content = bytearray()
    while len(content) < size:
        remaining = size - len(content)
        block = stream.read(remaining)
        if not isinstance(block, (bytes, bytearray)) or not 0 < len(block) <= remaining:
            raise ValueError("导入配置上传不完整，请重试")
        content.extend(block)
    return content


def _object(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("重复的配置字段")
    return values


def parse_upload(stream, total_length):
    """Read only the bounded big-endian prefix and UTF-8 JSON, never the audio."""
    if type(total_length) is not int or not 7 <= total_length <= MAX_PREPARE:
        raise ValueError("导入请求长度无效或超限")
    size = int.from_bytes(_read_exact(stream, 4), "big")
    audio_size = total_length - 4 - size
    if not 2 <= size <= MAX_OPTIONS or not 0 < audio_size <= MAX_UPLOAD:
        raise ValueError("配置长度无效，或音频为空或超出大小限制")
    raw = _read_exact(stream, size)
    try:
        options = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, OverflowError, RecursionError):
        raise ValueError("导入配置须为无重复字段的 UTF-8 JSON 对象") from None
    return validate_options(options), audio_size


def _python(root, env, module):
    return [str(root / env / "Scripts/python.exe"), "-B", "-X", "utf8", "-m", module]


def _ready(info):
    return info["ready"] and 0 in info["keys"] and not info.get("shared")


def _audio(control, song, stage, key=None):
    """Return after cache validation. Library owns staging, proofs and rollback."""
    lib = control.library
    root = lib.root
    info = lib.info(song)
    if info.get("shared"):
        raise BatchError("演唱文件仅能使用其中已有的音轨和调号")
    if stage == "separate":
        if _ready(info):
            return
        source = lib.source(song)
        if not source.is_file():
            raise BatchError("找不到登记的音频原件，无法进行 Kim 分离")
        cmd = [*_python(root, ".venv-r2", "separation"), "--input", str(source)]
        lib.separate(song, lambda tmp: control.runner([*cmd, "--out", str(tmp)]))
    elif not _ready(info):
        raise BatchError("原调 Kim 音轨不可用，请重新分离")
    elif stage == "harmony":
        if info["harmony"]:
            return
        cmd = _python(root, ".venv-r2", "separation.harmony")
        lib.derive(song, None, lambda tmp: control.runner([*cmd, "--dir", str(tmp)]))
    elif stage == "melody":
        if info["melody"]:
            return
        cmd = _python(root, ".venv-dsp", "dsp")
        lib.analyse(song, lambda tmp: control.runner([*cmd, "melody", "--dir", str(tmp)]))
    elif stage == "pitch":
        # Harmony and melody may each invalidate an old pitch cache. Consult
        # the current layout for every key, not the snapshot at import time.
        if key in info["keys"]:
            return
        cmd = _python(root, ".venv-dsp", "dsp")
        lib.derive(song, key, lambda tmp: control.runner(
            [*cmd, "pitch", "--dir", str(tmp), "--semitones", str(key)]))
    else:
        raise BatchError("不支持的音频处理阶段")
    info = lib.info(song)
    if (not _ready(info) or (stage in ("harmony", "melody") and not info[stage])
            or (stage == "pitch" and key not in info["keys"])):
        raise BatchError("处理结果缺失或未通过曲库校验")


def _align(control, song, lyrics):
    lib = control.library
    info = lib.info(song)
    if not _ready(info):
        raise BatchError("找不到有效的原调分轨")
    if info.get("lyrics"):
        return False
    folder, entry = lib.folder(song), lib.entries[song]
    try:
        draft = lyrics_store.prepare(folder, entry, dict(op="align", revision="", **lyrics))
    except lyrics_store.Conflict:
        raise
    except ValueError:
        raise BatchError("请核对时间是否在曲长内，或检查已有歌词记录") from None
    snapshot = lib.alignment_source(song)
    duration = entry["frames"] / RATE
    result = lyric_jobs.run_alignment(lib.root, snapshot[0], draft, duration, control.runner)
    if lib.alignment_source(song) != snapshot:
        raise BatchError("对齐期间原调音轨发生变化，请重新对齐")
    pending = lyrics_store.aligned(draft, result, duration)
    # Commit compares the original empty revision again. Never replace a
    # document that arrived during the worker's run, even on a first import.
    lyrics_store.commit(lib.folder(song), lib.entries[song], pending)
    return True


def _stage_error(stage):
    if stage == "lyrics":
        return "请核对歌词时间、原调音轨和本机对齐环境"
    if stage == "export":
        return "请检查所选音轨、编码环境和磁盘空间"
    return "请检查音频、处理环境及磁盘空间"


def _run(control, song, steps, progress, *, lyrics=None, exporting=False):
    failures = {}
    preserved = False
    for index, (stage, title, key) in enumerate(steps, 1):
        progress(f"（{index}/{len(steps) + int(exporting)}）{title}")
        try:
            if stage == "lyrics":
                preserved = not _align(control, song, lyrics)
            else:
                _audio(control, song, stage, key)
        except Exception as exc:
            # Unexpected errors may contain input text, filenames or logs.
            reason = str(exc) if isinstance(exc, BatchError) else _stage_error(stage)
            if isinstance(exc, lyrics_store.Conflict):
                reason = "歌词已有更新，保留当前版本"
            failures.setdefault(reason, []).append(title)
            if stage == "separate":
                break
    if failures:
        errors = [f"{'、'.join(titles)}失败，{reason}" for reason, titles in failures.items()]
        raise BatchError("。".join(errors) + "。已通过校验的成果会保留，重试可复用。")
    return preserved


def _pitch_steps(keys):
    return [("pitch", f"{PITCH_ENGINE} 变调（{key:+d} 半音）", key) for key in keys if key]


def prepare(control, song, options, progress):
    """Prepare one ordinary song. Never select, play or modify the controller."""
    opts = validate_options(options)
    info = control.library.info(song)
    if info.get("shared"):
        raise ValueError("导入的演唱文件不能重新分离、分析或变调")
    steps = []
    if not _ready(info):
        steps.append(("separate", "Kim 人声与伴奏分离", None))
    if opts["harmony"] and not info["harmony"]:
        steps.append(("harmony", "主唱与和声分离", None))
    if opts["melody"] and not info["melody"]:
        steps.append(("melody", "旋律分析", None))
    recheck_keys = bool(steps)
    kept = opts["lyrics"] is not None and bool(info.get("lyrics"))
    if opts["lyrics"] is not None and not kept:
        steps.append(("lyrics", "原唱歌词对齐", None))
    steps.extend(_pitch_steps(k for k in opts["keys"] if recheck_keys or k not in info["keys"]))
    if not steps:
        progress("复用已校验的歌曲资料")
    kept = _run(control, song, steps, progress, lyrics=opts["lyrics"]) or kept
    return "歌曲已准备好，已保留原有歌词" if kept else "歌曲已准备好"


def export(control, song, options, target: Path, progress):
    """Fill missing ordinary keys, then delegate to the trusted HTML writer."""
    opts = validate_export(options)
    lib = control.library
    info = lib.info(song)
    keys, codec = opts["keys"], opts["codec"]
    steps = []
    if info.get("shared"):
        if not set(keys).issubset(info["keys"]):
            raise ValueError("只能导出演唱文件内已有的调号")
    else:
        if not _ready(info):
            steps.append(("separate", "Kim 人声与伴奏分离", None))
        steps.extend(_pitch_steps(k for k in keys if k not in info["keys"]))
    _run(control, song, steps, progress, exporting=True)
    total = len(steps) + 1
    progress(f"（{total}/{total}）导出演唱文件（{codec.upper()}）")
    try:
        if not set(keys).issubset(lib.info(song)["keys"]):
            raise BatchError("选定的调号不再可用，请重新选择")
        return lib.export_song(song, keys, codec, target)
    except BatchError:
        raise
    except Exception:
        raise BatchError("导出演唱文件失败，" + _stage_error("export") + "。已生成的音轨可以复用。") from None
