"""Private, per-process, disk-backed downloads for generated singing files only."""
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import stat
import tempfile
from urllib.parse import quote

from .library import MAX_SHARED_UPLOAD, child
from .songfile_manifest import MAX_BYTES as DECODED_LIMIT

MAX_HTML = MAX_SHARED_UPLOAD
TOKEN = re.compile(r"[0-9a-f]{40}")
BLOCK = 256 * 1024


def is_html(name):
    return isinstance(name, str) and name.lower().endswith((".html",".htm"))


def check_export_size(entry, info, keys):
    """Apply the manifest's decoded-WAV bound before any rendering or staging."""
    if info.get("shared"):
        tracks = entry["shared_tracks"]
        count = sum(3 if tracks[str(key)]["backing"] else 2 for key in keys)
    else:
        count = (3 if info["harmony"] else 2) * len(keys)
    if (entry["frames"] * 8 + 4096) * count > DECODED_LIMIT:
        raise ValueError("所选音轨解码后合计超过 2 GiB，请减少导出调号。单个调号也超限时请使用较短的音频。")


def _filename(value):
    fallback = "演唱文件.html"
    if (not isinstance(value,str) or not value.lower().endswith(".html") or
            not value.isprintable() or value.strip()!=value or value.startswith(".") or
            re.search(r'[<>:"/\\|?*]',value) or PureWindowsPath(value).is_reserved()):
        return fallback
    # Limit the suggested name even on filesystems with byte-based limits.
    return value if len(value.encode("utf8"))<=240 else fallback


def attachment(name):
    return ("attachment; filename=\"sing-along.html\"; filename*=UTF-8''"
            + quote(_filename(name),safe=""))


def _stamp(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("演唱文件位置无效")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class Exports:
    """Caller holds the controller lock for registry changes. No upload is registered."""

    def __init__(self, root):
        self.root = root
        self.folder = None
        self.index = None
        self.latest = None
        self.latest_stamp = None

    def reserve(self):
        if self.folder is None:
            base = child(self.root,"work","r8","app","exports")
            base.mkdir(parents=True,exist_ok=True)
            self.folder = Path(tempfile.mkdtemp(prefix="session-",dir=base))
        if self.index is None:
            # Keep only the most recent result in RAM. This private temporary
            # file retains tiny records for older links for this session only.
            self.index = tempfile.TemporaryFile(dir=self.folder)
        while True:
            token = secrets.token_hex(20)
            target = child(self.folder,token+".html")
            if not os.path.lexists(target):
                return token,target

    def publish(self, token, song, keys, filename):
        path = child(self.folder,token+".html")
        stamp = _stamp(path.lstat())
        if not 0 < stamp[2] <= MAX_HTML:
            raise ValueError("导出文件为空或超过 2 GiB，请减少调号或选用 Opus")
        public = dict(id=token,song=song,filename=_filename(filename),bytes=stamp[2],
                      keys=list(keys),url="/api/exports/"+token)
        line = json.dumps((stamp,public),ensure_ascii=False).encode() + b"\n"
        position = self.index.seek(0,os.SEEK_END)
        try:
            self.index.write(line)
            self.index.flush()
        except OSError:
            self.index.truncate(position)
            raise
        self.latest, self.latest_stamp = public, stamp

    def _records(self):
        self.index.seek(0)
        for line in self.index:
            stamp, public = json.loads(line)
            yield tuple(stamp), public

    def open(self, token):
        if self.latest is None or not TOKEN.fullmatch(token):
            raise FileNotFoundError
        stream = None
        try:
            path = child(self.folder,token+".html")
            stamp = _stamp(path.lstat())
            if token == self.latest["id"] and stamp == self.latest_stamp:
                public = self.latest
            else:
                public = next((info for expected,info in self._records()
                               if info["id"]==token and expected==stamp),None)
            if public is None:
                raise FileNotFoundError
            stream = path.open("rb")
            if _stamp(os.fstat(stream.fileno())) != stamp:
                raise FileNotFoundError
            return stream, public
        except (OSError,ValueError):
            if stream is not None:
                stream.close()
            raise FileNotFoundError from None

    def discard(self, token, expected=None):
        # Never recurse or touch an unrelated file, even if the directory changed.
        if not TOKEN.fullmatch(token):
            return
        try:
            path = child(self.folder,token+".html")
            stamp = _stamp(path.lstat())
            if expected is None or expected == stamp:
                path.unlink()
        except (OSError,ValueError):
            pass

    def close(self):
        if self.index is not None:
            try:
                for stamp, public in self._records():
                    self.discard(public["id"], stamp)
            except (OSError,ValueError,TypeError,KeyError):
                pass
            finally:
                self.index.close()
                self.index = None
        if self.folder is not None:
            try:
                self.folder.rmdir()
            except OSError:
                pass
        self.latest = self.latest_stamp = self.folder = None
