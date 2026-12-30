"""Lazy, single-threaded ownership of PortAudio and its Windows drivers."""

import atexit
import ctypes
import ctypes.util
import importlib
import os
import queue
import sys
import threading
from concurrent.futures import Future
from pathlib import Path

from . import native
from .player import RATE


_LEASE = threading.Lock()  # PortAudio and sounddevice have process-global state.


def _initialize():
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows")
    wasapi_only = os.environ.get("CHUNCHONG_WASAPI_ONLY") == "1"
    if "sounddevice" in sys.modules:
        sd = sys.modules["sounddevice"]
        if sd._initialized:
            raise RuntimeError("sounddevice 已由其他线程或模块初始化，请重启并让播放器独占初始化")
        if wasapi_only and sd._libname.lower().endswith("-asio.dll"):
            raise RuntimeError("已加载 ASIO 库，切换纯 WASAPI 模式需要重启进程")
        sd._initialize()
    else:
        # sounddevice probes PATH first, then picks the wheel's DLL according
        # to SD_ENABLE_ASIO. Change the environment only around this import.
        if wasapi_only and any(ctypes.util.find_library(name) for name in (
                "portaudio", r"bin\libportaudio-2.dll", "lib/libportaudio.dylib")):
            raise RuntimeError("发现外部 PortAudio，无法保证仅加载无 ASIO 的 DLL，未初始化设备")
        old = os.environ.pop("SD_ENABLE_ASIO", None)
        try:
            if not wasapi_only:
                os.environ["SD_ENABLE_ASIO"] = "1"
            sd = importlib.import_module("sounddevice")
        finally:
            os.environ.pop("SD_ENABLE_ASIO", None)
            if old is not None:
                os.environ["SD_ENABLE_ASIO"] = old
    return sd


def _open(sd, route, callback, finished):
    output, source = route.output, route.source
    asio = output.api == "ASIO"
    if asio:
        out_opts = sd.AsioSettings(channel_selectors=[route.left - 1, route.right - 1])
        nout = 2
        if source:
            in_opts = sd.AsioSettings(channel_selectors=[route.channel - 1])
            nin = 1
        native.require_clock(output)
    else:
        out_opts = sd.WasapiSettings(exclusive=False, auto_convert=False)
        nout = len(output.outputs)
        sd.check_output_settings(device=output.index, channels=nout, dtype="float32",
                                 samplerate=RATE, extra_settings=out_opts)
        if source:
            in_opts = sd.WasapiSettings(exclusive=False, auto_convert=False)
            nin = len(source.inputs)
            sd.check_input_settings(device=source.index, channels=nin, dtype="float32",
                                    samplerate=RATE, extra_settings=in_opts)
    settings = dict(samplerate=RATE, dtype="float32", blocksize=0, latency="low",
                    finished_callback=finished, dither_off=True)
    if source:
        return sd.Stream(device=(source.index, output.index), channels=(nin, nout),
                         extra_settings=(in_opts, out_opts), callback=callback, **settings)

    def output_only(outdata, frames, times, flags):
        callback(None, outdata, frames, times, flags)

    return sd.OutputStream(device=output.index, channels=nout, extra_settings=out_opts,
                           callback=output_only, **settings)


class PortAudio:
    """All commands except the actual driver callback run on one owner thread."""

    def __init__(self):
        self._sd = None
        self._stream = None
        self._jobs = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run, name="ChunChong-Audio", daemon=True)
        self._thread.start()

    def _run(self):
        while (job := self._jobs.get()) is not None:
            future, fn, args = job
            try:
                future.set_result(fn(*args))
            except Exception as exc:
                future.set_exception(exc)

    def _call(self, fn, *args):
        future = Future()
        self._jobs.put((future, fn, args))
        return future.result()

    def enumerate(self):
        return self._call(self._enumerate)

    def _enumerate(self):
        self._stop()
        if self._sd is None:
            if not _LEASE.acquire(blocking=False):
                raise RuntimeError("进程内已有播放器使用音频驱动")
            try:
                self._sd = _initialize()
                # Run owner-thread cleanup before sounddevice's own exit handler.
                atexit.register(self.close)
            except Exception:
                _LEASE.release()
                raise
        else:
            # PortAudio's cached list does not track hot-plug changes.
            self._sd._terminate()
            try:
                self._sd._initialize()
            except Exception:
                self._sd = None
                _LEASE.release()
                raise
        sd = self._sd
        items, warnings = native.devices_from(sd)
        if os.environ.get("CHUNCHONG_WASAPI_ONLY") == "1":
            warnings.append("当前仅枚举 WASAPI 共享设备，未启用 ASIO。")
        elif not hasattr(ctypes.CDLL(sd._libname), "PaAsio_GetOutputChannelName"):
            warnings.append(f"{Path(sd._libname).name} 未包含 ASIO，检查 PortAudio 路径并重启。")
        elif not any(d.api == "ASIO" for d in items):
            warnings.append("已加载 ASIO 版 PortAudio，未发现可用 ASIO 设备。")
        else:
            warnings.append("ASIO 列表为驱动报告的默认采样率，播放前将核对实际时钟。")
        return items, " ".join(warnings)

    def start(self, route, render, failed):
        self._call(self._start, route, render, failed)

    def _start(self, route, render, failed):
        sd = self._sd
        ended = False

        def callback(indata, outdata, frames, times, flags):
            nonlocal ended
            try:
                warning = f"音频流异常，{flags}" if flags else ""
                keep_going = render(indata, outdata, warning)
            except Exception as exc:
                outdata.fill(0)
                ended = True
                failed(f"播放回调失败，{exc}")
                raise sd.CallbackAbort from exc
            if not keep_going:
                ended = True
                raise sd.CallbackStop

        def cleanup():
            # A late completion must not close a newer stream.
            if self._stream is stream:
                if not ended:
                    failed("音频设备意外停止，请检查连接并手动刷新")
                self._stop()

        def finished():
            # PortAudio prohibits closing a stream from its audio thread.
            self._jobs.put((Future(), cleanup, ()))

        stream = _open(sd, route, callback, finished)
        self._stream = stream
        try:
            if stream.samplerate != RATE:
                raise RuntimeError(f"驱动返回 {stream.samplerate} Hz，需要 48000 Hz")
            stream.start()
        except Exception:
            self._stream = None
            stream.close()
            raise

    def stop(self):
        self._call(self._stop)

    def _stop(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close(ignore_errors=False)

    def _release(self):
        if self._sd is not None:
            try:
                self._stop()
            finally:
                try:
                    self._sd._terminate()
                finally:
                    self._sd = None
                    _LEASE.release()

    def close(self):
        if not self._thread.is_alive():
            return
        atexit.unregister(self.close)
        try:
            self._call(self._release)
        finally:
            self._jobs.put(None)
            self._thread.join()
