"""Direct loopback client; no proxies, redirects, remote commands or server-side paths."""
from http.client import HTTPConnection, HTTPException
from itertools import chain
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import quote

from .batch import MAX_OPTIONS, validate_options
from .library import MAX_UPLOAD, SONG_ID, upload_suffix
from .server import HOST, token_path
from .transfer import BLOCK, MAX_HTML, TOKEN, is_html


class Client:
    def __init__(self, port):
        self.port = port

    def _request(self, path, body=None, headers=None):
        upload = path.startswith(("/api/import?", "/api/prepare?"))
        conn = HTTPConnection(HOST, self.port, timeout=1800 if upload else 60)
        try:
            conn.request("GET" if body is None else "POST", path, body=body, headers=headers or {})
            response = conn.getresponse()
            result = json.loads(response.read().decode("utf-8"))
            if response.status != 200:
                raise RuntimeError(result.get("error", f"请求失败，HTTP {response.status}"))
            return result
        except (OSError, HTTPException, ValueError) as exc:
            raise RuntimeError(f"本地服务未响应，请确认已在 {HOST}:{self.port} 启动") from exc
        finally:
            conn.close()

    def state(self):
        return self._request("/api/state")

    def devices(self):
        return self._request("/api/devices")

    def action(self, args):
        return self._request("/api/action", json.dumps(args, allow_nan=False).encode(),
                             {"Content-Type": "application/json"})

    def lyrics(self, song, data=None):
        if not isinstance(song, str) or not SONG_ID.fullmatch(song):
            raise ValueError("请指定曲库中的歌曲 ID")
        path = f"/api/song/{song}/lyrics"
        if data is None:
            return self._request(path)
        if not isinstance(data.get("revision"), str):
            raise ValueError("修改歌词前须提供当前版本 revision")
        return self._request(path, json.dumps(data, allow_nan=False).encode(),
                             {"Content-Type":"application/json"})

    def upload(self, path: Path, options=None):
        upload_suffix(path.name, allow_shared=options is None)
        limit = MAX_HTML if is_html(path.name) else MAX_UPLOAD
        if not path.is_file() or not 0 < path.stat().st_size <= limit:
            raise ValueError("请指定本地音频（不超过 512 MiB）或演唱文件（不超过 2 GiB）")
        prefix = b""
        endpoint = "/api/import"
        if options is not None:
            payload = json.dumps(validate_options(options), ensure_ascii=False, allow_nan=False).encode()
            if len(payload) > MAX_OPTIONS:
                raise ValueError("导入设置过大")
            prefix = len(payload).to_bytes(4, "big") + payload
            endpoint = "/api/prepare"
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            chunks = chain((prefix,), iter(lambda: stream.read(BLOCK), b""))
            return self._request(endpoint + "?name=" + quote(path.name, safe=""), chunks,
                {"Content-Length": str(len(prefix)+size), "Content-Type": "application/octet-stream"})

    def export(self, song, options):
        if not isinstance(song, str) or not SONG_ID.fullmatch(song):
            raise ValueError("请指定曲库中的歌曲 ID")
        return self._request(f"/api/song/{song}/export", json.dumps(options, allow_nan=False).encode(),
                             {"Content-Type":"application/json"})

    def download(self, token, target: Path):
        if not TOKEN.fullmatch(token):
            raise ValueError("请指定 state 中的 export.id")
        if target.suffix.lower() != ".html" or os.path.lexists(target):
            raise ValueError("请指定尚不存在的 .html 文件")
        upload_suffix(target.name, allow_shared=True)
        conn = HTTPConnection(HOST, self.port, timeout=1800)
        try:
            conn.request("GET", "/api/exports/" + token)
            response = conn.getresponse()
            n = response.length
            if (response.status != 200 or response.headers.get_content_type() != "text/html"
                    or response.headers.get_content_disposition() != "attachment"
                    or n is None or not 0 < n <= MAX_HTML):
                raise RuntimeError("演唱文件尚未就绪或下载链接已失效")
            # Never open the supplied filename for writing or follow a redirect.
            with tempfile.TemporaryDirectory(dir=target.parent, prefix=".mingchang-") as tmp:
                ready = Path(tmp) / "download.html"
                with ready.open("xb") as out:
                    left = n
                    while left:
                        block = response.read(min(BLOCK, left))
                        if not block:
                            raise RuntimeError("本地演唱文件下载中断，请重试")
                        out.write(block)
                        left -= len(block)
                if os.name == "nt":
                    ready.rename(target)  # Windows refuses to replace an existing file.
                else:
                    os.link(ready, target)
            return dict(id=token, filename=target.name, bytes=n)
        except HTTPException as exc:
            raise RuntimeError("本地演唱文件下载中断，请重试") from exc
        finally:
            conn.close()

    def stop(self, root):
        path = token_path(root, self.port)
        if not path.is_file():
            raise RuntimeError("未找到该端口对应的本地服务令牌")
        token = json.loads(path.read_text(encoding="utf8"))["token"]
        return self._request("/api/stop", b"{}",
            {"Content-Type": "application/json", "X-MingChang-Stop": token})
