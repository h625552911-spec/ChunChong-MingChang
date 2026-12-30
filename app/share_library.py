"""Independent imported performances. No HTML, scripts or external paths in the catalog."""
from functools import lru_cache
import hashlib
import html
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from . import lyrics_store
from .audio import RATE, MAX_SECONDS, wave_frames


MAX_SHARED_UPLOAD = 2 * 1024**3
SUFFIXES = (".html", ".htm")
FILES = ("instrumental.wav", "vocals.wav", "backing.wav")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def regular(path, *, directory=False):
    s = path.lstat()
    require((stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
            and not getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            and path.resolve(strict=True) == path, "演唱文件含非独立文件或重定向路径")
    return path


def valid_key(key):
    return type(key) is int and -6 <= key <= 6


def check_keys(keys):
    require(isinstance(keys, (list, tuple)) and 1 <= len(keys) <= 13
            and all(valid_key(k) for k in keys) and len(set(keys)) == len(keys),
            "演唱文件需指定不重复的有效调号")


def _spool(source, stream, length):
    require(type(length) is int and 0 < length <= MAX_SHARED_UPLOAD, "演唱文件最大 2 GiB")
    h = hashlib.sha256()
    with source.open("xb") as out:
        while length:
            limit = min(length, 1024 * 1024)
            part = stream.read(limit)
            require(part and len(part) <= limit, "演唱文件上传长度不符")
            h.update(part)
            out.write(part)
            length -= len(part)
    return h.hexdigest()


def _canonical(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("utf8")


def _identity(data):
    # Ignore wrappers, script text, transport filenames, asset numbering and
    # JSON field order. Track order matters when the file has no original key.
    def asset(ref):
        if ref is None:
            return None
        value = data["assets"][ref]["sha256"]
        require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "内嵌资源摘要异常")
        return value

    content = {k: data[k] for k in ("title","artist","frames","codec","lyrics","melody")}
    content["cover"] = asset(data["cover"])
    content["tracks"] = [[t["key"], asset(t["inst"]), asset(t["vocals"]), asset(t.get("backing"))]
                         for t in data["tracks"]]
    return hashlib.sha256(b"mingchang-song-v1\0" + _canonical(content)).hexdigest()


def _validate(data):
    require(isinstance(data, dict) and data.get("format") == "mingchang-song"
            and type(data["version"]) is int and data["version"] == 1 and data["rate"] == RATE
            and type(data["frames"]) is int and 0 < data["frames"] <= RATE * MAX_SECONDS
            and data["codec"] in ("opus","flac") and isinstance(data["tracks"], list)
            and isinstance(data["lyrics"], list) and isinstance(data["assets"], dict),
            "演唱文件版本、格式或长度不符")
    for field in ("title", "artist"):
        text = data[field]
        require(isinstance(text, str) and not lyrics_store.CONTROL.search(text)
                and len(text) <= 4096, "演唱文件标题或作者无效")
    check_keys([track["key"] for track in data["tracks"]])


def _existing(lib, field, digest):
    for item in tuple(lib.entries.values()):
        if item.get("shared") and item.get(field) == digest:
            require(lib.info(item["id"])["ready"], "重复演唱文件的本地音轨已损坏，未覆盖")
            return item["id"]
    return None


def ingest(lib, stream, length):
    from .library import child, write_json
    require(type(length) is int and 0 < length <= MAX_SHARED_UPLOAD, "演唱文件最大 2 GiB")
    with tempfile.TemporaryDirectory(dir=lib.base, prefix=".performance-") as tmp:
        work = Path(tmp)
        upload, decoded, ready = work / "upload.bin", work / "decoded", work / "ready"
        upload_sha = _spool(upload, stream, length)
        previous = _existing(lib, "upload_sha256", upload_sha)
        if previous:
            return previous
        decoded.mkdir()
        from .songfile import unpack
        data = unpack(upload, decoded)
        try:
            _validate(data)
            identity = _identity(data)
            previous = _existing(lib, "sha256", identity)
            if previous:
                return previous
            song = "song-" + identity[:24]
            destination = child(lib.base, song)
            require(song not in lib.entries and not os.path.lexists(destination), "演唱文件目录冲突，未覆盖")
            ready.mkdir()
            item = dict(id=song, shared=True, title=data["title"], artist=data["artist"],
                        frames=data["frames"], rate=RATE, sha256=identity, upload_sha256=upload_sha,
                        shared_tracks={})
            _install_media(decoded, ready, data, item)
            write_json(ready / "song.json", item)
            if data["lyrics"]:
                _install_lyrics(ready, item, data["lyrics"])
            require(available(ready, item) == [t["key"] for t in data["tracks"]],
                    "演唱文件音轨回读检查失败")
        except (KeyError, TypeError, IndexError, OverflowError, RecursionError, UnicodeError):
            raise ValueError("演唱文件的曲目信息不完整") from None
        # Only a freshly built allowlisted directory crosses the publication boundary.
        require(not os.path.lexists(destination), "演唱文件目录已被占用")
        ready.rename(destination)
        lib.entries[song] = item
        return song


def _install_media(decoded, ready, data, entry):
    from .library import digest
    regular(decoded, directory=True)
    for track in data["tracks"]:
        name = str(track["key"])
        base = regular(decoded / name, directory=True)
        target = ready / "shared" / name
        target.mkdir(parents=True)
        backing = track.get("backing") is not None
        hashes = {}
        for filename in FILES[:3 if backing else 2]:
            dest = target / filename
            regular(base / filename).rename(dest)
            hashes[filename] = digest(dest)
        entry["shared_tracks"][name] = dict(backing=backing, sha256=hashes)
    if data["cover"] is not None:
        path = ready / "cover.jpg"
        regular(decoded / path.name).rename(path)
        entry["cover_sha256"] = digest(path)
        require(entry["cover_sha256"] == data["assets"][data["cover"]]["sha256"],
                "演唱文件封面校验失败")
    if data["melody"] is not None:
        path = ready / "melody.json"
        # Keep a dense curve within the same 16 MiB budget as its manifest.
        with path.open("xb") as f:
            f.write(_canonical(data["melody"]))
        entry["shared_melody_sha256"] = digest(path)
        require(melody(ready, entry) == data["melody"], "演唱文件旋律结构异常")


@lru_cache(maxsize=512)
def _wave_length(path, stamp):
    # The private decoder returns either PCM24 or float32; normal Kim proofs
    # remain float-only in library.py.
    return wave_frames(path)


def playback(folder, entry, key):
    from .library import _stamp, digest
    require(valid_key(key) and str(key) in entry["shared_tracks"], "演唱文件中没有该调号")
    row = entry["shared_tracks"][str(key)]
    require(type(row["backing"]) is bool, "演唱文件音轨布局异常")
    paths = []
    base = regular(folder / "shared" / str(key), directory=True)
    for name in FILES[:3 if row["backing"] else 2]:
        path = regular(base / name)
        stamp = _stamp(path)
        require(_wave_length(path, stamp) == entry["frames"]
                and digest(path) == row["sha256"][name] and _stamp(path) == stamp,
                "演唱音轨与本地登记的帧数或摘要不符")
        paths.append(path)
    # The HTML codec has already baked in the original-key common trim.
    return tuple(paths), 1.


def available(folder, entry):
    from .library import INVALID_CACHE
    keys = []
    tracks = entry.get("shared_tracks")
    if not isinstance(tracks, dict):
        return keys
    for raw in tracks:
        if not re.fullmatch("0|-?[1-6]", raw):
            continue
        try:
            playback(folder, entry, int(raw))
        except INVALID_CACHE:
            continue
        keys.append(int(raw))
    return keys


def melody(folder, entry):
    from .library import _melody, _stamp, digest
    path = regular(folder / "melody.json")
    stamp = _stamp(path)
    require(digest(path) == entry["shared_melody_sha256"], "演唱文件旋律校验失败")
    result = _melody(path, stamp, entry["frames"] / RATE)
    require(_stamp(path) == stamp, "读取期间演唱文件旋律已变化")
    return result


def cover(folder, entry):
    from .library import digest
    path = regular(folder / "cover.jpg")
    if digest(path) != entry.get("cover_sha256"):
        raise FileNotFoundError("演唱文件封面不符")
    return path


def _clock(microseconds):
    total, fraction = divmod(microseconds, 1_000_000)
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:06}"


def _editor_text(lines, duration):
    # The text editor parses up to six fractional digits. Keep cues distinct
    # at that precision, without rounding any of the actual stored line times.
    duration_us = int(duration * 1_000_000)
    if lines[0]["start"] is not None and duration_us >= len(lines):
        cues, previous = [], 0
        for i, line in enumerate(lines, 1):
            limit = duration_us - (len(lines) - i)
            start = min(limit - 1, max(previous, round(line["start"] * 1_000_000)))
            end = min(limit, max(start + 1, round(line["end"] * 1_000_000)))
            body = html.escape(line["text"], quote=False)
            cues.append(f"{i}\n{_clock(start)} --> {_clock(end)}\n{body}")
            previous = end
        text = "\n\n".join(cues)
        if len(text) <= lyrics_store.MAX_TEXT:
            return "srt", text
    text = "\n".join(row["text"] for row in lines)
    if len(text) > lyrics_store.MAX_TEXT:
        text = "".join(row["text"] for row in lines)
    return "txt", text


def _install_lyrics(folder, entry, rows):
    """Rebind public rows to a fresh local revision. Never copy a sender's revision."""
    plain = rows[0]["start"] is None
    duration = entry["frames"] / RATE
    validated = lyrics_store._lines(rows, duration, plain=plain)
    lines = [{k: r[k] for k in ("text", "start", "end")} for r in validated]
    # Use the same validated store and atomic writer as interactive edits.
    # Already parsed rows retain exact sub-second times, markup literals and
    # multi-line subtitles instead of round-tripping through a text parser.
    fmt, text = _editor_text(lines, duration)
    doc = dict(version=1, revision="", format=fmt, language="auto", text=text, lines=lines,
               method="plain" if plain else "source", offset=0., warning="")
    draft = lyrics_store._Draft(doc, lyrics_store._identity(entry), "save", registered=True)
    saved = lyrics_store.commit(folder, entry, draft)
    require(lyrics_store.load(folder, entry) == saved, "演唱文件歌词保存后校验不符")


def _effective_lines(doc, duration):
    rows, offset = doc["lines"], doc["offset"]
    if not rows or rows[0]["start"] is None:
        return [dict(text=r["text"], start=None, end=None) for r in rows]
    if (rows[0]["start"] + offset >= 0 and rows[-1]["end"] + offset <= duration
            and all(r["start"] + offset < r["end"] + offset for r in rows)):
        return [dict(text=r["text"], start=r["start"]+offset, end=r["end"]+offset) for r in rows]
    # Keep every cue and the original order even if a global shift pushes
    # several whole cues past one edge. Reserve a tiny interval for each.
    tick = min(1e-6, duration / (2 * len(rows)))
    out, previous = [], 0.
    for i, row in enumerate(rows):
        limit = duration - (len(rows) - i - 1) * tick
        start = max(previous, min(limit - tick, row["start"] + offset))
        end = min(limit, max(start + tick, row["end"] + offset))
        out.append(dict(text=row["text"], start=start, end=end))
        previous = end
    return out


def _suggestion(title):
    safe = re.sub(r'[<>:"/\\|?*]', "_", title)
    safe = "".join(c for c in safe if c.isprintable()).strip(" .")
    # Leave room for the prefix and extension both at download (240 UTF-8
    # bytes) and reimport (200 characters). Never form a Windows device name.
    safe = safe[:185].encode("utf8")[:210].decode("utf8", "ignore").rstrip(" .")
    return "春虫鸣唱 - " + (safe or "演唱文件") + ".html"


def _export_inputs(lib, song, keys):
    from .library import digest
    entry, folder = lib.entries[song], lib.folder(song)
    require(json.loads(regular(folder / "song.json").read_bytes()) == entry, "歌曲登记已变化，请重新载入")
    tracks, hashes = [], []
    for key in keys:
        paths, gain = lib.playback(song, key)
        tracks.append(dict(key=key, inst=paths[0], vocals=paths[1],
                           backing=paths[2] if len(paths)==3 else None, gain=gain))
        hashes.extend(digest(regular(path)) for path in paths)
    cover = None
    if (folder / "cover.jpg").exists() or entry.get("cover_sha256"):
        cover = regular(lib.cover(song))
        hashes.append(digest(cover))
    melody = None
    if entry.get("shared_melody_sha256") or entry.get("melody_cache"):
        melody = lib.melody(song)
    doc = lyrics_store.load(folder, entry)
    # Explicit public fields only. No original file, source name, paths,
    # checksums from the private catalog, alignment warnings or revision.
    payload = dict(title=entry["title"], artist=entry["artist"], frames=entry["frames"],
                   tracks=tracks, cover=cover, melody=melody,
                   lyrics=_effective_lines(doc, entry["frames"] / RATE))
    return payload, hashes, doc["revision"]


def export_song(lib, song, keys, codec, target):
    from .songfile import pack
    check_keys(keys)
    require(codec in ("opus", "flac"), "不支持的演唱文件编码")
    keys = tuple(keys)
    target = target.absolute()
    regular(target.parent, directory=True)
    require(target.suffix.lower() == ".html" and ".." not in target.parts
            and not target.is_relative_to(lib.base) and not os.path.lexists(target),
            "演唱文件导出目标已存在或无效")
    snapshot = _export_inputs(lib, song, keys)
    payload = snapshot[0]
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".pack-") as tmp:
        ready = Path(tmp) / "ready.html"
        pack(ready, codec=codec, **payload)
        require(0 < regular(ready).stat().st_size <= MAX_SHARED_UPLOAD, "演唱文件为空或超过 2 GiB")
        require(_export_inputs(lib, song, keys) == snapshot, "导出期间曲目内容变化，请重试")
        regular(target.parent, directory=True)
        if os.name == "nt":
            ready.rename(target)  # refuses a competing destination on Windows
        else:
            os.link(ready, target)
    return _suggestion(payload["title"])
