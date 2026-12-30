"""Song-bound lyric documents. Only the public schema is written to lyrics.json."""
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
from threading import RLock


LANGUAGES = ("auto", "zh", "yue", "en", "ja", "ko", "fr", "de", "it", "pt", "ru", "es")
FORMATS = ("txt", "lrc", "srt", "vtt")
METHODS = ("plain", "source", "neural", "acoustic", "manual")
RATE = 48000
MAX_JSON = 4 * 1024 * 1024
MAX_TEXT = 200_000
MAX_LINES = 4000
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_LOCK = RLock()


class Conflict(ValueError):
    """The editor lost a compare-and-swap race."""


def _empty():
    return dict(version=1, revision="", format="txt", language="auto", text="", lines=[],
                method="plain", offset=0.0, warning="")


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _number(value):
    return type(value) in (float, int) and -1e12 <= value <= 1e12 and math.isfinite(value)


def _string(value, limit):
    return isinstance(value, str) and len(value) <= limit and not CONTROL.search(value)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf8")


def _revision(identity, doc, salt):
    # Bind a random version to the registered original, independent of the
    # current key, generated audio, file location, settings and playback mode.
    body = _canonical([identity, salt, dict(doc, revision="")])
    return salt + hashlib.sha256(body).hexdigest()[:40]


class _Draft(dict):
    """Keep the target and edit intent outside JSON, including for the first save."""

    def __init__(self, doc, identity, intent, registered):
        super().__init__(doc)
        self.identity = identity
        self.intent = intent
        self.registered = registered
        self.seal = _revision(identity, self, self["revision"])

    def check(self):
        try:
            intact = self.seal == _revision(self.identity, self, self["revision"])
        except (KeyError, TypeError, ValueError, RecursionError):
            intact = False
        _require(intact, "歌词草稿在处理期间已改变，请重新提交")


def _regular(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    _require(kind and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
             and (directory or info.st_nlink == 1), "歌词存储位置不安全")
    return info


def _bytes(path):
    info = _regular(path)
    if info is None:
        return None
    _require(0 < info.st_size <= MAX_JSON, "本地歌词或曲目记录大小异常")
    with path.open("rb") as f:
        _require(os.path.samestat(info, os.fstat(f.fileno())), "读取期间本地文件发生变化")
        raw = f.read(MAX_JSON + 1)
    _require(len(raw) == info.st_size, "读取期间本地文件发生变化")
    return raw


def _json(raw):
    try:
        data = json.loads(raw.decode("utf8"))
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("本地歌词或曲目记录无法解析，原文件已保留") from None
    _require(isinstance(data, dict), "本地记录格式无效")
    return data


def _identity(entry):
    _require(isinstance(entry, dict), "缺少曲目登记")
    song, digest, frames = entry.get("id"), entry.get("sha256"), entry.get("frames")
    _require(_string(song, 128) and song and "/" not in song and "\\" not in song
             and isinstance(digest, str) and re.fullmatch("[a-fA-F0-9]{64}", digest)
             and type(frames) is int and 0 < frames <= RATE * 10**12
             and entry.get("rate", RATE) == RATE, "曲目身份或时长无效")
    return song, digest.lower(), frames


def _target(folder, entry):
    folder = Path(folder)
    _require(folder.is_absolute() and _regular(folder, directory=True)
             and folder.resolve(strict=True) == folder, "曲目目录无效或已重定向")
    identity = _identity(entry)
    registration = _bytes(folder / "song.json")
    if registration is not None:
        _require(_identity(_json(registration)) == identity, "曲目登记已变化，请重新载入")
    return folder / "lyrics.json", identity


def _time(value, duration, *, offset=False):
    if offset:
        _require(_number(value) and -duration < value < duration, "偏移量必须是小于曲长的有限秒数")
    else:
        _require(_number(value) and 0 <= value < duration, "歌词起点超出歌曲范围")
    return float(value)


def _lines(rows, duration, *, plain=False):
    _require(isinstance(rows, list) and 0 < len(rows) <= MAX_LINES, "歌词行数无效")
    result = []
    previous_end = 0.
    total = 0
    for i, row in enumerate(rows, 1):
        _require(isinstance(row, dict) and {"text", "start", "end"} <= row.keys()
                 and row.keys() <= {"text", "start", "end", "review"}, "歌词行结构无效")
        text, start, end = row["text"], row["start"], row["end"]
        _require(_string(text, MAX_TEXT) and text.strip(), "歌词行内容无效")
        total += len(text)
        _require(total <= MAX_TEXT + MAX_LINES, "展开后的歌词过长")
        if plain:
            _require(start is None and end is None, "未定时歌词不应混入时间")
        else:
            start = _time(start, duration)
            _require(_number(end) and previous_end <= start < end <= duration,
                     f"第 {i} 行时间倒置、重叠或超出歌曲范围")
            previous_end = end = float(end)
        line = dict(text=text, start=start, end=end)
        if "review" in row:
            _require(type(row["review"]) is bool, "待校正标记必须为布尔值")
            line["review"] = row["review"]
        result.append(line)
    return result


def _validated(doc, duration):
    _require(isinstance(doc, dict) and doc.keys() == _empty().keys(), "歌词文档字段无效")
    _require(type(doc["version"]) is int and doc["version"] == 1
             and doc["language"] in LANGUAGES and doc["format"] in FORMATS
             and doc["method"] in METHODS and _string(doc["text"], MAX_TEXT) and doc["text"].strip()
             and _string(doc["revision"], 128) and _string(doc["warning"], 2048),
             "歌词文档版本、语言或内容无效")
    return dict(doc, offset=_time(doc["offset"], duration, offset=True),
                lines=_lines(doc["lines"], duration, plain=doc["method"] == "plain"))


def _current(path, identity, expected=None):
    raw = _bytes(path)
    doc = _json(raw) if raw is not None else _empty()
    rev = doc.get("revision")
    if expected is not None and rev != expected:
        raise Conflict("歌词版本已变化，请重新载入后再提交")
    if raw is not None:
        doc = _validated(doc, identity[2] / RATE)
        _require(re.fullmatch("[0-9a-f]{64}", rev) and rev == _revision(identity, doc, rev[:24]),
                 "歌词记录与当前原件或版本不符，已保留原文件")
    return doc, raw


def load(folder, entry):
    try:
        return _current(*_target(folder, entry))[0]
    except (OSError, RuntimeError, TypeError, UnicodeError):
        raise ValueError("无法读取本地歌词，请检查曲目目录和文件") from None


@lru_cache(maxsize=256)
def _summary(path, identity, stamp):
    return _current(path, identity)[0]["revision"]


def summary(folder, entry):
    """Keep only a version string in the state cache. Never block playback on bad data."""
    try:
        path, identity = _target(folder, entry)
        s = _regular(path)
        rev = _summary(path, identity, (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)) if s else ""
        return dict(lyrics=bool(rev), lyrics_revision=rev)
    except (OSError, ValueError, RuntimeError, TypeError, OverflowError):
        return dict(lyrics=False, lyrics_revision="")


def _adjust(current, data, duration):
    old = current["lines"]
    _require(old, "请先导入歌词")
    offset = _time(data.get("offset"), duration, offset=True)
    if "starts" not in data:
        return dict(current, offset=offset)
    starts = data["starts"]
    _require(isinstance(starts, list) and len(starts) == len(old), "请提交与歌词行数相同的起点数组")
    starts = [_time(s, duration) for s in starts]
    _require(all(a < b for a, b in zip(starts, starts[1:])), "歌词起点必须严格递增")
    updated = []
    for i, (line, start) in enumerate(zip(old, starts)):
        stop = starts[i+1] if i+1 < len(old) else duration
        end = line["end"]
        # Contiguous cues share one boundary. Keep real gaps, including the
        # silence after the last subtitle, whenever their old end is usable.
        if end is None or (i+1 < len(old) and end == old[i+1]["start"]):
            end = stop
        elif end <= start:
            end = start + (end - line["start"])
        row = dict(line, start=start, end=min(stop, end))
        if start != line["start"] and "review" in row:
            row["review"] = False
        updated.append(row)
    # A worker's statistics refer to the original run. After manual edits keep
    # just the import notices and a fresh count from the remaining flags.
    from lyrics.formats import parse
    warning = parse(current["text"], fmt=current["format"], duration=duration)["warning"]
    count = sum(row.get("review", False) for row in updated)
    if count:
        warning = (warning + f" 请复核标记的 {count} 行。").strip()
    return dict(current, offset=offset, lines=updated, method="manual", warning=warning)


def _import(current, data, duration):
    from lyrics.formats import parse

    aligning = data["op"] == "align"
    text = data.get("text", current["text"] if aligning else None)
    _require(_string(text, MAX_TEXT) and text.strip(), "请提供有效的歌词原文")
    same = (aligning and (text == current["text"]
                          or text.splitlines() == current["text"].splitlines()))
    language = data.get("language", current["language"] if same else "auto")
    _require(language in LANGUAGES, "不支持的歌词语言")
    fmt = data.get("format", current["format"] if same else "auto")
    parsed = parse(text, fmt=fmt, duration=duration)
    rows = parsed["lines"]
    method = "source" if rows[0]["start"] is not None else "plain"
    doc = dict(_empty(), **parsed, language=language, text=text, method=method,
               revision=current["revision"])
    # Textareas may have normalized line endings. Never reattach anchors by
    # position alone after edits, or discard new timestamps in timed imports.
    if (aligning and parsed["format"] == current["format"]
            and (same or parsed["format"] == "txt")
            and [r["text"] for r in rows] == [r["text"] for r in current["lines"]]):
        doc.update(lines=current["lines"], method=current["method"], offset=current["offset"])
    return doc


def prepare(folder, entry, data):
    """Validate an edit without writing anything or changing the given inputs."""
    _require(isinstance(data, dict) and _string(data.get("revision"), 128),
             "歌词请求必须提供当前版本 revision")
    op = data.get("op")
    _require(op in ("save", "align", "adjust"), "不支持的歌词操作")
    fields = {"offset", "starts"} if op == "adjust" else {"text", "format", "language"}
    _require(data.keys() <= fields | {"op", "revision"}, "歌词请求含有不支持的参数")
    try:
        path, identity = _target(folder, entry)
        registered = _regular(path.parent / "song.json") is not None
        current, _ = _current(path, identity, data["revision"])
    except (OSError, RuntimeError, TypeError, UnicodeError):
        raise ValueError("无法读取当前歌词版本，请重新载入") from None
    duration = identity[2] / RATE
    doc = (_adjust if op == "adjust" else _import)(current, data, duration)
    return _Draft(_validated(doc, duration), identity, op, registered)


def aligned(document, result, duration):
    """Accept timing only. Never take replacement text or worker metadata."""
    _require(isinstance(document, _Draft) and document.intent == "align", "缺少待对齐的歌词草稿")
    document.check()
    _require(_number(duration) and duration == document.identity[2] / RATE, "对齐时长与原件不符")
    _require(isinstance(result, dict) and result.get("method") in ("acoustic", "neural")
             and result.get("text", document["text"]) == document["text"], "对齐结果无效")
    rows = _lines(result.get("lines"), duration)
    _require(len(rows) == len(document["lines"]), "对齐结果行数与原文不符")
    for src, row in zip(document["lines"], rows):
        _require(row["text"] == src["text"], "对齐结果与原文不符")
        row["text"] = src["text"]
    warning = result.get("warning", "")
    _require(_string(warning, 2048), "对齐提示无效")
    if re.search(r"[/\\:\r\n@]", warning):
        warning = "请核对对齐结果。"
    warning = " ".join(filter(None, (document["warning"], warning)))
    doc = dict(document, method=result["method"], lines=rows, warning=warning)
    return _Draft(_validated(doc, duration), document.identity, "aligned", document.registered)


@contextmanager
def _writer(folder):
    # Windows delete-on-close releases this exclusive claim even on a crash.
    # On POSIX an advisory lock on the directory needs no lockfile.
    if os.name == "nt":
        try:
            fd = os.open(folder / ".lyrics.lock",
                         os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_TEMPORARY, 0o600)
        except FileExistsError:
            raise Conflict("歌词正在保存，请重新读取后重试") from None
    else:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.name != "nt":
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def _stage(folder, raw):
    fd, name = tempfile.mkstemp(dir=folder, prefix=".lyrics-", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def _backup(folder, rev, raw):
    history = folder / ".lyrics-history"
    if _regular(history, directory=True) is None:
        history.mkdir(mode=0o700)
    _require(_regular(history, directory=True) and history.resolve(strict=True) == history,
             "歌词历史目录不安全")
    dest = history / (rev + ".json")  # verified, fixed-size hex revision
    saved = _bytes(dest)
    if saved is None:
        with _stage(history, raw) as temp:
            if os.name == "nt":
                temp.rename(dest)  # fails if destination appeared during staging
            else:
                os.link(temp, dest)
    else:
        _require(saved == raw, "历史版本与当前文件不一致，已取消保存")


def commit(folder, entry, document):
    """Publish a prepared edit atomically, preserving the exact previous bytes."""
    _require(isinstance(document, _Draft) and document.intent in ("save", "adjust", "aligned"),
             "请先完成歌词校验或对齐")
    document.check()
    try:
        path, identity = _target(folder, entry)
        _require(identity == document.identity, "目标曲目与歌词草稿不符")
        doc = _validated(document, identity[2] / RATE)
        expected = doc["revision"]
        doc["revision"] = _revision(identity, doc, secrets.token_hex(12))
        raw = _canonical(doc) + b"\n"
        _require(len(raw) <= MAX_JSON, "歌词文档过大")
        with _LOCK, _writer(path.parent):
            _, old = _current(path, identity, expected)
            with _stage(path.parent, raw) as temp:
                if old is not None:
                    _backup(path.parent, expected, old)
                _require(_target(folder, entry) == (path, identity)
                         and (not document.registered or _regular(path.parent / "song.json")),
                         "曲目登记已变化，已取消保存")
                if _current(path, identity, expected)[1] != old:
                    raise Conflict("本地歌词在保存期间发生变化，请重新载入")
                os.replace(temp, path)
        return doc
    except (OSError, RuntimeError, TypeError, UnicodeError):
        raise ValueError("无法保存本地歌词，请检查目录、文件占用和剩余空间") from None
