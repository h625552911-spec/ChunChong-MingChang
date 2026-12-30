"""Shared service and tray lifetime, plus source-tree background startup."""
from contextlib import contextmanager
import os
import secrets
import subprocess
import sys
import time

from .library import child
from .server import HOST, PORT, LocalServer, live_server, take_lock

LAUNCH_ID = "MINGCHANG_SOURCE_LAUNCH_ID"


def _notify(tray, action):
    if tray is not None:
        try:
            getattr(tray, action)()
        except Exception:
            pass  # A broken native icon cannot prevent draining or shutdown.


def run_server(control, port, *, nonce=None, no_tray=False, fallback=False,
               ready=None, stopping=None):
    """Own the controller from here through the last worker and then remove the icon."""
    tray = None
    try:
        try:
            server = LocalServer(control, port, nonce=nonce)
        except OSError as exc:
            if not fallback or not port or getattr(exc, "winerror", None) not in (10048, 10013):
                raise
            server = LocalServer(control, 0, nonce=nonce)
        with server:
            try:
                if not no_tray:
                    try:
                        from .tray import Tray
                        tray = Tray(server.server_port, server.request_shutdown)
                        if tray.start() is False:
                            print("托盘图标暂不可用，仍可通过停止命令退出。", file=sys.stderr, flush=True)
                    except Exception:
                        print("托盘未能启动，仍可通过停止命令退出。", file=sys.stderr, flush=True)
                if ready is not None:
                    ready(server)
                else:
                    print(f"春虫鸣唱已启动 http://{HOST}:{server.server_port}/   Ctrl+C 停止", flush=True)
                server.serve_forever(poll_interval=.2)
            except KeyboardInterrupt:
                pass
            finally:
                _notify(tray, "stopping")
                if stopping is not None:
                    stopping()
    finally:
        try:
            control.close()
        finally:
            _notify(tray, "close")


@contextmanager
def _lock(root, name, timeout=0):
    path = child(root, "work", "app", name)
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with path.open("a+b") as handle:
        while not take_lock(handle):
            if time.monotonic() >= deadline:
                raise RuntimeError("本目录的播放器已运行、正在启动或正在收尾，请稍后再试")
            time.sleep(.1)
        yield


def serve_source(root, port, no_tray=False):
    from .controller import Controller
    from .library import Library
    from engine import Engine
    # Keep this lock through Controller.close(), after the socket is gone.
    with _lock(root, "instance.lock"):
        nonce = os.environ.pop(LAUNCH_ID, None)
        run_server(Controller(Library(root), Engine()), port, no_tray=no_tray, nonce=nonce)


def _spawn(root, port, no_tray):
    nonce = secrets.token_hex(16)
    command = [sys.executable, "-E", "-s", "-B", "-X", "utf8", "-m", "app",
               "--port", str(port), "serve"]
    if no_tray:
        command.append("--no-tray")
    log_path = child(root, "work", "app", "startup.log")
    with log_path.open("wb") as log:
        proc = subprocess.Popen(command, cwd=root, env={**os.environ, LAUNCH_ID:nonce},
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.monotonic() + 90
    while proc.poll() is None:
        record = live_server(root, port)
        # The venv redirector may be a different process from the server.
        if record and record["nonce"] == nonce:
            return record
        if time.monotonic() >= deadline:
            raise RuntimeError("后台启动时间过长，请稍后重试或查看 work/app/startup.log")
        time.sleep(.1)
    raise RuntimeError("后台启动失败，请检查端口占用或查看 work/app/startup.log")


def start_source(root, port=None, *, no_browser=False, no_tray=False):
    with _lock(root, "command.lock", 100):
        record = live_server(root)
        existing = record is not None
        if existing:
            if port and record["port"] != port:
                raise RuntimeError(f"本目录的播放器已在端口 {record['port']} 运行，请使用已有端口")
        else:
            with _lock(root, "instance.lock"):
                pass  # A draining controller no longer has a token.
            record = _spawn(root, PORT if port is None else port, no_tray)
        if live_server(root, record["port"]) != record:
            raise RuntimeError("本机播放器已退出，请重新启动")
        url = f"http://{HOST}:{record['port']}/"
        if not no_browser:
            try:
                os.startfile(url)
            except OSError as exc:
                raise RuntimeError(f"请在默认浏览器中打开 {url}") from exc
        return dict(url=url, port=record["port"], pid=record["pid"], existing=existing)


def stop_source(root, port=None):
    from .client import Client
    with _lock(root, "command.lock", 100):
        record = live_server(root, port)
        if not record:
            raise RuntimeError("未找到本目录对应的运行中服务，请检查端口")
        return Client(record["port"]).stop(root)
