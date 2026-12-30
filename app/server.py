"""Strict loopback HTTP API and an explicit public UI file list."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import socket
import threading
import time
import traceback
from urllib.parse import parse_qsl, urlsplit

from .batch import MAX_PREPARE
from .controller import Busy
from .library import MAX_UPLOAD, SONG_ID, child, write_json
from .transfer import BLOCK, MAX_HTML, TOKEN, attachment, is_html

HOST = "127.0.0.1"
PORT = 17861
MAX_LYRICS_REQUEST = 3 * 1024**2  # Fits 200k Unicode scalars even in ASCII-escaped JSON.
STATIC = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/player.css": ("player.css", "text/css"),
    "/melody.js": ("melody.js", "text/javascript"),
    "/lyrics.css": ("lyrics.css", "text/css"),
    "/lyrics.js": ("lyrics.js", "text/javascript"),
    "/transfer.css": ("transfer.css", "text/css"),
    "/transfer.js": ("transfer.js", "text/javascript"),
    "/guide.css": ("guide.css", "text/css"),
    "/guide.js": ("guide.js", "text/javascript"),
    "/app.js": ("app.js", "text/javascript"),
}


def token_path(root, port):
    return child(root, "work", "app", f"server-{port}.json")


def take_lock(handle):
    """Process lifetime lease. A byte beyond the JSON keeps token reads usable."""
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(1024 * 1024)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except (PermissionError, BlockingIOError):
        return False


def live_server(root, port=None):
    """Only accept a live, local, locked owner record. Never probe a candidate socket."""
    folder = child(root, "work", "app")
    paths = [token_path(root, port)] if port else folder.glob("server-*.json")
    found = None
    for path in paths:
        match = re.fullmatch(r"server-([1-9][0-9]{0,4})\.json", path.name)
        if not match or int(match[1]) > 65535:
            continue
        try:
            with child(folder, path.name).open("r+b") as handle:
                if take_lock(handle):
                    continue  # Stale token, including after a crash.
                handle.seek(0)
                record = json.loads(handle.read(4097))
                if (type(record["pid"]) is not int or record["pid"] <= 0
                        or not re.fullmatch("[0-9a-f]{64}", record["token"])
                        or not re.fullmatch("[0-9a-f]{32}", record["nonce"])):
                    continue
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if found is not None:
            raise RuntimeError("本目录存在多个播放器实例，请明确指定端口")
        found = dict(pid=record["pid"], port=int(match[1]), nonce=record["nonce"])
    return found


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False
    request_queue_size = 24

    def __init__(self, control, port=PORT, *, nonce=None):
        self.control = control
        self.root = control.library.root
        self.secret = secrets.token_hex(32)
        self.slots = threading.BoundedSemaphore(16)
        self.token = None
        self._owner = None
        self._stop_lock = threading.Lock()
        self._serving = self._requested = False
        super().__init__((HOST, port), Handler)
        try:
            path = token_path(self.root, self.server_port)
            write_json(path, {"pid": os.getpid(), "token": self.secret,
                              "nonce": nonce or secrets.token_hex(16)})
            self._owner = path.open("r+b")
            if not take_lock(self._owner):
                raise RuntimeError("本地服务令牌已被占用")
            self.token = path
        except BaseException:
            self.server_close()
            raise

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def request_shutdown(self):
        # Both tray callbacks and HTTP requests may arrive while starting.
        # BaseServer.shutdown() blocks forever if the loop never started.
        with self._stop_lock:
            if self._requested:
                return
            self._requested = True
            active = self._serving
        if active:
            self.shutdown()

    def serve_forever(self, poll_interval=.2):
        with self._stop_lock:
            if self._requested:
                return
            self._serving = True
        try:
            super().serve_forever(poll_interval)
        finally:
            with self._stop_lock:
                self._serving = False

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            request.settimeout(20)
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def server_close(self):
        try:
            if self._owner is not None:
                identity = os.fstat(self._owner.fileno())
                self._owner.close()
                self._owner = None
                path, self.token = self.token, None
                if path:
                    # On Windows a simultaneous launcher reading the record can
                    # briefly deny deletion. Never remove a replacement file.
                    for attempt in range(41):
                        try:
                            if os.path.samestat(identity, path.lstat()):
                                path.unlink()
                            break
                        except FileNotFoundError:
                            break
                        except PermissionError:
                            if attempt == 40:
                                raise
                            time.sleep(.025)
        finally:
            super().server_close()


class Handler(BaseHTTPRequestHandler):
    server_version = "MingChang"
    sys_version = ""

    def log_message(self, *args):
        pass  # request URIs may include personal filenames

    def _headers(self, code, length, content_type, *, filename=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "microphone=(), camera=(), geolocation=()")
        if filename is not None:
            self.send_header("Content-Disposition", attachment(filename))
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; frame-ancestors 'none'")
        else:
            self.send_header("Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()

    def _send(self, code, data, content_type="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        self._headers(code,len(data),content_type)
        if self.command != "HEAD":
            self.wfile.write(data)

    def _download(self, token):
        stream, info = self.server.control.download(token)
        with stream:
            remaining = info["bytes"]
            self._headers(200,remaining,"text/html; charset=utf-8",filename=info["filename"])
            try:
                while remaining:
                    block = stream.read(min(BLOCK,remaining))
                    if not block:
                        self.close_connection = True
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
            except OSError:
                self.close_connection = True  # Never append JSON to a partial attachment.

    def send_error(self, code, message=None, explain=None):
        self._send(code, {"error": "请求不受支持" if message is None or message.isascii() else message})
        # An immediate close with an unread POST body can reset the Windows TCP
        # connection before the client receives the error. Half-close first.
        if self.command == "POST":
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(.1)
                for _ in range(16):
                    if not self.rfile.read1(65536):
                        break
            except OSError:
                pass

    def _allowed(self):
        authority = f"{HOST}:{self.server.server_port}"
        origin = "http://" + authority
        h = self.headers
        if (h.get_all("Host") != [authority] or h.get_all("Origin", [origin]) != [origin] or
                h.get_all("Sec-Fetch-Site", ["none"]) not in (["none"], ["same-origin"])):
            return False
        if "Referer" in h:
            refs = h.get_all("Referer")
            if len(refs) != 1 or not refs[0].startswith(origin + "/"):
                return False
        return True

    def _handle(self):
        try:
            if not self._allowed():
                return self.send_error(403, "只允许本机同源访问")
            if not self.requestline.split()[1].startswith("/") or self.requestline.split()[1].startswith("//"):
                return self.send_error(400, "请求路径无效")
            parts = urlsplit(self.path)
            if self.command == "GET":
                if parts.path.startswith("/api/exports/"):
                    token = parts.path.removeprefix("/api/exports/")
                    if parts.query or parts.fragment or not TOKEN.fullmatch(token):
                        return self.send_error(404,"演唱文件未就绪或链接已失效")
                    return self._download(token)
                return self._get(parts.path)
            return self._post(parts.path, parts.query)
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except (json.JSONDecodeError, UnicodeError, RecursionError, OverflowError):
            self.send_error(400, "请求数据格式不正确，请使用 UTF-8")
        except ValueError as exc:
            self.send_error(400, str(exc))
        except (Busy, RuntimeError) as exc:
            self.send_error(409, str(exc))
        except FileNotFoundError:
            self.send_error(404, "所请求的文件还未就绪")
        except Exception:
            if self.path.startswith(("/api/song/","/api/import","/api/prepare","/api/exports/")):
                return self.send_error(500, "歌曲资料读取或保存失败，请检查本机文件与权限")
            traceback.print_exc()
            self.send_error(500, "本地服务处理失败，请查看服务控制台")

    do_GET = do_POST = _handle

    def _get(self, path):
        control = self.server.control
        if path == "/api/state":
            return self._send(200, control.state())
        if path == "/api/devices":
            return self._send(200, control.devices())
        if path in STATIC:
            filename, mime = STATIC[path]
            data = child(self.server.root, "web", filename).read_bytes()
            return self._send(200, data, mime + "; charset=utf-8")
        match = re.fullmatch(r"/api/song/([^/]+)/(cover|melody|lyrics)", path)
        if match:
            song, asset = match.groups()
            lib = control.library
            if SONG_ID.fullmatch(song) and song in lib.entries:
                if asset == "cover":
                    return self._send(200, lib.cover(song).read_bytes(), "image/jpeg")
                if asset == "lyrics":
                    return self._send(200, control.lyrics(song))
                return self._send(200, lib.melody(song))
        self.send_error(404, "资源不存在")

    def _post(self, path, query):
        upload = path in ("/api/import","/api/prepare")
        operation = re.fullmatch(r"/api/song/([^/]+)/(lyrics|export)",path)
        if operation and (not SONG_ID.fullmatch(operation[1])
                          or operation[1] not in self.server.control.library.entries):
            return self.send_error(404, "曲库中没有这首歌")
        if not upload and (query or (not operation and path not in {"/api/action", "/api/stop"})):
            return self.send_error(404, "接口不存在")
        h = self.headers
        mime = "application/octet-stream" if upload else "application/json"
        if len(h.get_all("Content-Type", [])) != 1 or h.get_content_type() != mime:
            return self.send_error(415, "该接口需要 " + mime)
        if ("Transfer-Encoding" in h or len(h.get_all("Content-Length", [])) != 1
                or not re.fullmatch("[0-9]{1,12}", h["Content-Length"])):
            return self.send_error(400, "请指定完整且唯一的请求长度")
        size = int(h["Content-Length"])
        if upload:
            pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                              errors="strict", max_num_fields=1)
            if not pairs or pairs[0][0] != "name":
                return self.send_error(400, "请提供文件名 name")
            name = pairs[0][1]
            prepare = path == "/api/prepare"
            limit = MAX_PREPARE if prepare else MAX_HTML if is_html(name) else MAX_UPLOAD
            if size > limit:
                return self.send_error(413,"上传过大，音频最多 512 MiB，演唱文件最多 2 GiB")
            receive = self.server.control.prepare if prepare else self.server.control.ingest
            return self._send(200,receive(name,self.rfile,size))
        limit = MAX_LYRICS_REQUEST if operation and operation[2]=="lyrics" else 16384
        if size > limit:
            return self.send_error(413,"请求过大，歌词请求最多 3 MiB，控制参数最多 16 KiB")
        raw = self.rfile.read(size)
        if len(raw) != size:
            return self.send_error(400, "请求内容不完整")
        data = json.loads(raw.decode("utf-8"))
        if operation:
            control = self.server.control
            action = control.edit_lyrics if operation[2]=="lyrics" else control.export
            return self._send(200, action(operation[1],data))
        if path == "/api/stop":
            token = h.get("X-MingChang-Stop", "")
            if "Origin" in h or not token.isascii() or not secrets.compare_digest(token, self.server.secret):
                return self.send_error(403, "仅限项目本地停止命令")
            try:
                self._send(200, {"message": "正在关闭，运行中的处理任务会完成后退出"})
            finally:
                self.server.request_shutdown()
            return
        self._send(200, self.server.control.action(data))
