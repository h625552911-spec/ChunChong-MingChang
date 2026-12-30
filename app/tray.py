"""Optional service tray. Only the tray thread touches windows or the sampler."""
import math
import os
import threading


OPEN, GUIDE, COPY, STOP = 101, 102, 103, 104
START_TIMEOUT = 1.5
CLOSE_TIMEOUT = 2.0


def _native(tray):
    from .tray_win import Window
    return Window(tray)


def _sampler():
    from .tray_stats import UsageSampler
    return UsageSampler()


def _open_url(url):
    os.startfile(url)


class Tray:
    """Best-effort, one-shot lifetime. start() reports initial icon visibility.

    For isolated checks pass open_url(str), confirm() -> bool, copy_address(str)
    or a window_factory(tray) and sampler_factory(). No native imports on import.
    """

    def __init__(self, port, shutdown, *, open_url=None, confirm=None, copy_address=None,
                 window_factory=None, sampler_factory=None):
        self.port = port
        self.url = f"http://127.0.0.1:{port}/"
        self._shutdown = shutdown
        self._open = open_url or _open_url
        self._confirm = confirm
        self._copy = copy_address
        self._factory = window_factory
        self._sampler_factory = sampler_factory or _sampler
        self._sampler = None
        self._usage = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread = self._window = None
        self._busy = False
        self.is_stopping = self.closing = self.visible = False
        self.hwnd = 0

    def start(self):
        with self._lock:
            if (self.is_stopping or (self._factory is None and os.name != "nt")
                    or type(self.port) is not int or not 1 <= self.port <= 65535):
                return False
            if self._thread is None:
                thread = threading.Thread(target=self._run, daemon=True, name="MingChang-Tray")
                try:
                    thread.start()
                except Exception:
                    return False
                self._thread = thread
        self._ready.wait(START_TIMEOUT)
        return self.visible

    def _run(self):
        try:
            window = (self._factory or _native)(self)
            with self._lock:
                if self.closing:
                    return
                self._window = window
            window.run()
        except Exception:
            # Missing shell, unavailable user session or failed initialization:
            # pythonw may have no console. The HTTP service stays independent.
            pass
        finally:
            with self._lock:
                self._window = self._sampler = None
                self._publish(0, False)

    def _publish(self, hwnd, visible):
        self.hwnd, self.visible = hwnd or 0, bool(visible)
        self._ready.set()

    def _wake(self):
        window = self._window
        if window is not None:
            try:
                window.wake()
            except Exception:
                pass  # The periodic timer also observes the flags.

    def stopping(self):
        """Mark an external shutdown without calling the service back."""
        with self._lock:
            self.is_stopping = True
        self._wake()

    def close(self):
        with self._lock:
            self.is_stopping = self.closing = True
            thread = self._thread
        self._wake()
        if thread is not None and thread is not threading.current_thread():
            thread.join(CLOSE_TIMEOUT)

    def _sample(self):
        try:
            if self._sampler is None:
                self._sampler = self._sampler_factory()
            cpu, memory, count = self._sampler.sample()
            cpu_text = (f"{cpu:.1f}%" if type(cpu) in (float, int) and math.isfinite(cpu)
                        and cpu >= 0 else "—")
            ram_text = (f"{memory / 1048576:.1f} MiB" if type(memory) is int and memory > 0
                        else "—")
            processes = str(count) if type(count) is int and count > 0 else "—"
            self._usage = f"CPU {cpu_text} · 内存 {ram_text} · 进程 {processes}"
        except Exception:
            self._usage = "CPU — · 内存 — · 进程 —"

    @property
    def status(self):
        state = "正在收尾" if self.is_stopping else "运行中"
        return f"春虫鸣唱 · {state} · 端口 {self.port}"

    @property
    def usage(self):
        return self._usage or "CPU 等待采样 · 内存 等待采样"

    @property
    def tooltip(self):
        return (self.status + "\n" + self.usage)[:127]

    @property
    def menu(self):
        return ((0, self.status), (0, self.usage), None,
                (OPEN, "打开 Web UI"), (GUIDE, "新手引导"), (COPY, "复制本地地址"), None,
                (STOP, "正在收尾…" if self.is_stopping else "停止服务并退出"))

    def _command(self, command):
        # Modal Windows dialogs dispatch nested messages. Do not hold the
        # lifecycle lock while calling a dialog or any external callback.
        with self._lock:
            if self.is_stopping or self._busy or self._window is None:
                return
            self._busy = True
            window = self._window
        try:
            if command == OPEN:
                self._open(self.url)
            elif command == GUIDE:
                self._open(self.url + "?guide=1")
            elif command == COPY:
                (self._copy or window.copy_address)(self.url)
            elif command == STOP and (self._confirm or window.confirm)():
                with self._lock:
                    if self.is_stopping:
                        return
                    self.is_stopping = True
                self._wake()
                threading.Thread(target=self._request_shutdown, daemon=True,
                                 name="MingChang-TrayStop").start()
        except Exception:
            pass
        finally:
            with self._lock:
                self._busy = False

    def _request_shutdown(self):
        try:
            self._shutdown()
        except Exception:
            pass
