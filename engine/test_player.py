"""Offline transport and mocked PortAudio tests. Never import sounddevice."""

from concurrent.futures import ThreadPoolExecutor
import ctypes as ct
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

from . import Engine, native, windows
from .player import Device, FADE_FRAMES, RATE


OUT = Device("out", "speakers", "WASAPI", (), ("1", "2", "3", "4"), RATE, 6)
IN = Device("in", "mic", "WASAPI", ("1", "2"), (), RATE, 17)
ASIO = Device("asio", "studio", "ASIO", ("A", "B"), ("1", "2", "3", "4"), 44100, 42, "id")


class CallbackStop(Exception):
    pass


class CallbackAbort(Exception):
    pass


class FakeStream:
    def __init__(self, kw, log):
        self.kw = kw
        self.log = log
        self.samplerate = kw["samplerate"]
        self.started = self.closed = False

    def start(self):
        self.log("start")
        self.started = True

    def stop(self):
        self.log("stop")
        self.started = False

    def close(self, ignore_errors=True):
        self.log("close")
        self.closed = True

    def tick(self, n, inputs=None, warning=""):
        shape = self.kw["channels"]
        width = shape[1] if isinstance(shape, tuple) else shape
        out = np.full((n, width), np.nan, np.float32)
        args = (out, n, None, warning)
        try:
            self.kw["callback"](*((inputs,) + args if isinstance(shape, tuple) else args))
        except (CallbackStop, CallbackAbort):
            self.kw["finished_callback"]()
        return out


class Playback(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / "work/r5/engine"
        scratch.mkdir(parents=True, exist_ok=True)
        tmp = TemporaryDirectory(dir=scratch)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = np.tile([[.5, -.25], [-.125, .25]], (5500, 1)).astype("float32")
        self.b = np.tile([[.125, .5], [.375, -.125]], (5500, 1)).astype("float32")
        self.a_path = self.write("伴奏[测试]", self.a, subtype="PCM_24")
        self.b_path = self.write("vocals", self.b)
        self.engine = Engine()
        self.calls = []
        self.streams = []
        self.fake = Mock(_libname="mock-asio.dll", CallbackStop=CallbackStop,
                         CallbackAbort=CallbackAbort)
        self.fake._terminate.side_effect = lambda: self.log("terminate")
        self.fake._initialize.side_effect = lambda: self.log("initialize")
        self.fake.Stream.side_effect = self.open
        self.fake.OutputStream.side_effect = self.open
        self.fake.AsioSettings.side_effect = lambda **kw: kw["channel_selectors"]
        self.fake.WasapiSettings.side_effect = lambda **kw: kw
        self.listing = [ASIO, replace(ASIO, id="other", index=43), OUT, IN,
                        replace(OUT, id="slow", rate=44100)]
        self.enterContext(patch.object(windows, "_initialize", side_effect=self.initialize))
        self.enterContext(patch.object(windows.ctypes, "CDLL"))
        self.enterContext(patch.object(native, "devices_from", side_effect=lambda sd: (self.listing, [])))
        self.enterContext(patch.object(native, "_asio_clsid", return_value="id"))
        self.clock = self.enterContext(patch.object(native, "_read_clock", return_value=RATE))
        self.addCleanup(self.engine.close)

    def write(self, name, samples, rate=RATE, subtype="FLOAT"):
        path = str(self.root / (name + ".wav"))
        sf.write(path, samples, rate, subtype=subtype)
        return path

    def log(self, action):
        self.calls.append((action, threading.get_ident()))

    def initialize(self):
        self.log("import")
        return self.fake

    def open(self, **kw):
        self.log("open")
        stream = FakeStream(kw, self.log)
        self.streams.append(stream)
        return stream

    def ready(self, *route):
        e = self.engine
        e.load(self.a_path, self.b_path)
        result = e.devices()
        self.assertTrue(result["devices"])
        json.dumps(result, allow_nan=False)
        e.configure(*route)
        self.assertFalse(self.streams)
        e.play()
        return self.streams[-1]

    def test_offline(self):
        e = self.engine
        e.load(self.a_path)
        e.mix(0., .6)
        e.seek(.025)
        self.assertEqual(e.status()["position"], .025)
        self.assertEqual(e.status()["duration"], len(self.a) / RATE)
        self.assertRaises(RuntimeError, e.play)
        self.assertRaises(ValueError, e.configure, "out", 1, 2)
        e.pause()
        e.close()
        e.close()
        self.assertFalse(self.calls)
        self.assertRaises(RuntimeError, e.play)

    def test_invalid_files_and_controls_do_not_replace_tracks(self):
        e = self.engine
        e.load(self.a_path)
        old = e.status()
        for paths in [("relative.wav",), (self.write("slow", self.a, 44100),),
                      (self.write("mono", self.a[:, 0]),),
                      (self.a_path, self.write("short", self.b[:-1])),
                      (self.write("bad", np.full((2, 2), np.nan)),)]:
            self.assertRaises(ValueError, e.load, *paths)
        for bad in [True, -1, 2.5, float("nan"), float("inf"), None, "1"]:
            self.assertRaises(ValueError, e.mix, bad, 1)
        self.assertRaises(ValueError, e.seek, float("inf"))
        self.assertEqual(old, e.status())
        e.seek(-.05)
        self.assertEqual(e.status()["position"], 0)
        e.seek(100)
        self.assertEqual(e.status()["position"], e.status()["duration"])

    def test_three_stems_and_legacy_mix_in_one_stereo_pair(self):
        e = self.engine
        backing = self.a * .25
        c = self.write("和声", backing)
        e.load(self.a_path, self.b_path, c, gain=.75)
        self.assertTrue(e.status()["has_backing"])
        e.mix(.75, .375)
        self.assertEqual(e.status()["backing"], .375)
        e.devices()
        e.configure("out", 4, 2, "in", 2)
        e.play()
        stream = self.streams[-1]
        mic = np.full((5001, 2), [.9, -.625], np.float32)
        out = stream.tick(5001, mic)
        ref = .75 * (.75 * self.a + .375 * (self.b + backing))
        np.testing.assert_allclose(out[:, (3, 1)], ref[:5001], atol=1e-7)
        self.assertFalse(out[:, (0, 2)].any())
        self.assertEqual(e.status()["peaks"], [*np.abs(ref[:5001]).max(axis=0), .625])
        self.assertEqual(e.status()["position"], 5001 / RATE)
        e.pause()
        e.mix(0, 0, 1)
        e.configure("asio", 4, 2)
        e.play()
        stream = self.streams[-1]
        self.assertEqual(stream.kw["channels"], 2)
        self.assertEqual(stream.kw["extra_settings"], [3, 1])
        np.testing.assert_array_equal(stream.tick(5), .75 * backing[5001:5006])
        e.seek((len(backing) - 3) / RATE)
        tail = stream.tick(16)
        np.testing.assert_array_equal(tail[:3], .75 * backing[-3:])
        self.assertFalse(tail[3:].any())
        self.assertFalse(e.status()["playing"])
        self.assertEqual(e.status()["peaks"], [0., 0., 0.])

    def test_three_track_load_failures_keep_current_transport(self):
        e = self.engine
        c = self.write("backing", self.a * .125)
        e.load(self.a_path, self.b_path, c, gain=.6)
        e.mix(0, 0, .5)
        e.devices()
        e.configure("out", 1, 2)
        e.play()
        stream = self.streams[-1]
        stream.tick(17)
        before = e.status()
        for invalid in [self.write("short", self.a[:-1]),
                        self.write("wrong-rate", self.a, 44100),
                        self.write("mono", self.a[:, 0]),
                        self.write("nan", np.full(self.a.shape, np.nan)),
                        self.write("inf", np.full(self.a.shape, np.inf)),
                        "relative.wav", str(self.root / "absent.wav")]:
            with self.assertRaises(ValueError):
                e.load(self.a_path, self.b_path, invalid)
        self.assertRaises(ValueError, e.load, self.a_path, None, c)
        self.assertRaises(ValueError, e.load, self.a_path, c, self.write("empty", self.a[:0]))
        for invalid in (False, -.01, 1.001, "0.2", float("inf"), float("nan")):
            self.assertRaises(ValueError, e.load, self.a_path, self.b_path, c, gain=invalid)
            self.assertRaises(ValueError, e.mix, .1, .2, invalid)
        self.assertEqual(before, e.status())
        self.assertFalse(stream.closed)
        np.testing.assert_allclose(stream.tick(5)[:, :2], self.a[17:22] * (.125 * .5 * .6))

    def test_independent_mix_memory_and_single_dual_triple_transitions(self):
        e = self.engine
        c = self.write("backing", self.b * .25)
        self.assertFalse(e.status()["has_backing"])
        self.assertEqual(e.status()["backing"], 0.)
        def levels():
            s = e.status()
            return s["inst"], s["vocals"], s["backing"], s["has_backing"]
        e.load(self.a_path, self.b_path)
        e.mix(.8, .1, 0)
        self.assertRaises(ValueError, e.mix, .8, .1, .1)
        self.assertEqual(levels(), (.8, .1, 0., False))
        e.load(self.a_path, self.b_path, c, gain=.6)
        self.assertEqual(levels(), (.8, .1, .1, True))
        e.mix(.6, .7, .3)
        e.load(self.a_path)
        e.mix(1, 0)
        e.load(self.a_path, self.b_path)
        self.assertEqual(levels(), (.8, .1, 0., False))
        self.assertEqual(e._trim, 1.)
        e.load(self.a_path, self.b_path, c)
        self.assertEqual(levels(), (.6, .7, .3, True))
        e.mix(.9, .25)
        self.assertEqual(levels(), (.9, .25, .25, True))
        e.load(self.a_path)
        self.assertEqual(levels(), (1., 0., 0., False))
        e.close()
        self.assertFalse(e.status()["has_backing"])
        self.assertFalse(self.calls)

    def test_all_seven_corners_and_common_gain_applied_once(self):
        e = self.engine
        e.devices()
        e.configure("out", 1, 2)
        # The loudest combination can be any solo, pair or the full mix.
        # Place it in the short last chunk, and exercise both polarities.
        ceiling = 10 ** (-1 / 20)
        for dominant in range(1, 8):
            count = dominant.bit_count()
            values = [1.5 / count if dominant & (1 << i) else -.125 for i in range(3)]
            paths = []
            for i, v in enumerate(values):
                data = np.zeros((65537, 2), dtype="float32")
                data[-1] = (v, -v)
                paths.append(self.write(f"stem-{i}", data))
            for gain in (1., .75, .5):
                e.load(*paths, gain=gain)
                trim = min(gain, ceiling / 1.5)
                self.assertAlmostEqual(e._trim, trim)
                for mask in range(8):
                    gains = [int(bool(mask & (1 << i))) for i in range(3)]
                    e.seek(65536 / RATE)
                    e.mix(*gains)
                    e.play()
                    out = self.streams[-1].tick(3)
                    expected = sum(g * v for g, v in zip(gains, values)) * trim
                    np.testing.assert_allclose(out[0, :2], [expected, -expected], atol=1e-7)
                    self.assertFalse(out[1:].any())
                    self.assertLessEqual(float(np.abs(out).max()), ceiling + 1e-7)
        e.load(*paths, gain=0.)
        e.seek(65536 / RATE)
        e.play()
        self.assertFalse(self.streams[-1].tick(1).any())

    def test_live_faders_are_independent_and_sample_continuous(self):
        e = self.engine
        n = FADE_FRAMES
        a = np.tile([.125, .125], (2000, 1))
        b = np.tile([.5, 0.], (2000, 1))
        c = np.tile([0., .5], (2000, 1))
        e.load(self.write("a", a), self.write("b", b), self.write("c", c), gain=.75)
        e.devices()
        e.configure("out", 1, 2)
        e.play()
        stream = self.streams[-1]
        e.mix(0, 1, 1)
        np.testing.assert_array_equal(stream.tick(3)[:, :2], .375)
        e.mix(0, 0, 0)
        first = stream.tick(n // 2)
        np.testing.assert_allclose(first[:, 0], .375 * (1 - np.arange(1, n//2+1) / n))
        np.testing.assert_array_equal(first[:, 0], first[:, 1])
        e.mix(0, 1, 0)
        e.mix(0, 1, 0)  # A repeated UI event must not restart a ramp.
        self.assertEqual(e.status()["backing"], 0.)
        out = np.concatenate([stream.tick(17), stream.tick(n - 17 + 4)])
        np.testing.assert_allclose(out[:n, 0], .1875 * (1 + np.arange(1, n+1) / n))
        np.testing.assert_allclose(out[:n//2, 1], .1875 * (1 - np.arange(1, n//2+1) / (n//2)))
        self.assertFalse(out[n//2:, 1:].any())
        np.testing.assert_array_equal(out[n:, 0], .375)
        e.mix(0, 0, 0)
        stream.tick(n)
        self.assertFalse(stream.tick(5).any())
        self.assertEqual(e.status()["peaks"], [0., 0., 0.])
        e.mix(1, 0, 0)
        stream.tick(5)
        e.seek(0)
        np.testing.assert_array_equal(stream.tick(4)[:, :2], a[:4] * .75)
        e.mix(0, 0, 1)
        stream.tick(5)
        e.pause()
        e.play()
        np.testing.assert_array_equal(self.streams[-1].tick(8)[:, :2], c[:8] * .75)

    def test_pregained_pitch_cache_is_not_attenuated_twice(self):
        e = self.engine
        ceiling = 10 ** (-1 / 20)
        # Simulate a baked-in -1 dB peak rounded up to a float32 sample.
        peak = np.nextafter(np.float32(ceiling), np.float32(1))
        self.assertGreater(float(peak), ceiling)
        paths = [self.write(f"pitch-{i}", np.full((10, 2), v))
                 for i, v in enumerate((.25, .25, float(peak) - .5))]
        e.load(*paths)
        self.assertEqual(e._trim, 1.)
        e.devices()
        e.configure("out", 1, 2)
        e.play()
        np.testing.assert_array_equal(self.streams[-1].tick(9)[:, :2], peak)

    def test_route_validation_and_refresh(self):
        e = self.engine
        e.devices()
        for route in [("out", 1, 1), ("out", 0, 2), ("out", 1, 5), ("in", 1, 2),
                      ("slow", 1, 2), ("out", True, 2), ("out", 1, 2, None, 1),
                      ("out", 1, 2, "in"), ("out", 1, 2, "in", 3),
                      ("out", 1, 2, "asio", 1), ("asio", 1, 2, "other", 1)]:
            self.assertRaises(ValueError, e.configure, *route)
        e.configure("out", 2, 1)
        self.listing = [replace(OUT, index=55)]
        e.devices()
        self.assertEqual(e._route.output.index, 55)
        self.listing = [replace(OUT, outputs=("L", "R"))]
        self.assertIn("重新选择", e.devices()["warning"])
        self.assertIsNone(e.status()["output_id"])
        self.assertFalse(self.streams)

    def test_wasapi_duplex_peaks_no_monitoring(self):
        stream = self.ready("out", 4, 1, "in", 2)
        self.assertEqual(stream.kw["device"], (17, 6))
        self.assertEqual(stream.kw["channels"], (2, 4))
        for opts in stream.kw["extra_settings"]:
            self.assertEqual(opts, dict(exclusive=False, auto_convert=False))
        mic = np.tile([.95, -.625], (16, 1))
        out = stream.tick(16, mic)
        np.testing.assert_array_equal(out[:, (3, 0)], (self.a + self.b)[:16])
        self.assertFalse(out[:, 1:3].any())
        e = self.engine
        self.assertEqual(e.status()["peaks"], [.625, .25, .625])
        e.mix(0, 0)
        self.assertFalse(stream.tick(16, mic).any())
        self.assertEqual(e.status()["peaks"], [0., 0., .625])
        e.pause()
        self.assertEqual(e.status()["peaks"], [0., 0., 0.])
        self.assertTrue(stream.closed)
        self.clock.assert_not_called()

    def test_stereo_oversized_buffer_seek_pause_resume_and_eof(self):
        e = self.engine
        first = self.ready("out", 2, 1)
        self.fake.Stream.assert_not_called()
        self.fake.check_input_settings.assert_not_called()
        e.play()
        self.assertEqual(len(self.streams), 1)
        e.mix(1, 0)
        out = first.tick(5501)
        np.testing.assert_array_equal(out[:, (1, 0)], self.a[:5501])
        self.assertFalse(out[:, 2:].any())
        e.pause()
        self.assertEqual(e.status()["position"], 5501 / RATE)
        e.play()
        last = self.streams[-1]
        first.kw["finished_callback"]()
        np.testing.assert_array_equal(last.tick(2)[:, (1, 0)], self.a[5501:5503])
        e.seek((len(self.a) - 3) / RATE)
        e.mix(0, 1)
        out = last.tick(8)
        np.testing.assert_array_equal(out[:3, (1, 0)], self.b[-3:])
        self.assertFalse(out[3:].any())
        e._audio._call(lambda: None)
        self.assertTrue(last.closed)
        self.assertFalse(e.status()["playing"])
        self.assertEqual(e.status()["position"], len(self.a) / RATE)
        e.play()
        self.assertEqual(e.status()["position"], 0.)

    def test_asio_mapping_actual_clock_and_stream_failures(self):
        stream = self.ready("asio", 4, 2, "asio", 2)
        self.assertEqual(stream.kw["channels"], (1, 2))
        self.assertEqual(stream.kw["extra_settings"], ([1], [3, 1]))
        self.assertEqual(stream.kw["device"], (42, 42))
        np.testing.assert_array_equal(stream.tick(8, np.ones((8, 1))), (self.a + self.b)[:8])
        self.assertEqual(self.engine.status()["peaks"][2], 1.)
        e = self.engine
        e.configure("asio", 1, 2)
        self.clock.return_value = 44100
        with self.assertRaisesRegex(RuntimeError, "44100"):
            e.play()
        self.assertEqual(len(self.streams), 1)
        self.assertFalse(e.status()["playing"])
        self.clock.return_value = RATE
        self.fake.OutputStream.side_effect = RuntimeError("busy")
        with self.assertRaisesRegex(RuntimeError, "busy"):
            e.play()
        self.assertEqual(e.status()["output_id"], "asio")
        self.assertIn("busy", e.status()["error"])
        self.assertEqual(e.status()["position"], 8 / RATE)

    def test_lost_device_and_callback_failure(self):
        stream = self.ready("out", 1, 2, "in", 1)
        stream.kw["finished_callback"]()
        e = self.engine
        e._audio._call(lambda: None)
        self.assertFalse(e.status()["playing"])
        self.assertIn("意外停止", e.status()["error"])
        e.play()
        out = self.streams[-1].tick(32, None)
        self.assertFalse(out.any())
        self.assertIn("回调失败", e.status()["error"])
        self.assertFalse(e.status()["playing"])

    def test_constant_trim_and_safe_material(self):
        e = self.engine
        self.ready("out", 1, 2)
        target = 10 ** (-1 / 20)
        for a, b, peak in [(1.25, -.5, 1.25), (-.5, 1.5, 1.5), (.75, .75, 1.5), (.75, .25, 1)]:
            e.load(self.write("i", np.full((16, 2), a)), self.write("v", np.full((16, 2), b)))
            e.play()
            for ga, gb in [(1, 1), (1, 0), (0, 1), (.25, .5), (0, 0)]:
                e.mix(ga, gb)
                out = self.streams[-1].tick(2)
                expected = (a * ga + b * gb) * (target / peak if peak > 1 else 1)
                np.testing.assert_allclose(out[:, :2], expected, atol=1.e-7)
                self.assertAlmostEqual(e.status()["peaks"][0], abs(expected), places=6)

    def test_one_owner_with_concurrent_http_style_commands(self):
        stream = self.ready("out", 1, 2)
        e = self.engine
        def run(i):
            e.seek(i / RATE)
            e.mix(1, i / 100)
            stream.tick(8)
            json.dumps(e.status(), allow_nan=False)
            if i % 10 == 0:
                e.devices()
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(run, range(100)))
            pool.submit(e.pause).result()
            pool.submit(e.play).result()
            pool.submit(e.close).result()
        ids = {ident for _, ident in self.calls}
        self.assertEqual(len(ids), 1)
        self.assertNotIn(threading.get_ident(), ids)
        self.assertTrue(all(s.closed for s in self.streams))


class ImportSafety(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows ABI")
    def test_read_only_asio_interface(self):
        device = replace(ASIO, clsid="12345678-1234-1234-1234-123456789abc")
        requested = []
        table = (ct.c_void_p * 16)()
        obj = ct.pointer(ct.cast(table, ct.POINTER(ct.c_void_p)))
        refs = []

        def slot(index, fn, *params):
            def call(this, *args):
                requested.append(index)
                return fn(*args)
            wrapped = ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, *params)(call)
            refs.append(wrapped)
            table[index] = ct.cast(wrapped, ct.c_void_p)

        def channels(nin, nout):
            nin[0], nout[0] = 2, 4
            return 0

        def get_rate(out):
            out[0] = RATE
            return 0

        slot(2, lambda: 0)
        slot(3, lambda hwnd: 1, ct.c_void_p)
        slot(9, channels, ct.POINTER(ct.c_long), ct.POINTER(ct.c_long))
        slot(13, get_rate, ct.POINTER(ct.c_double))

        def create(guid, outer, context, iid, target):
            ct.cast(target, ct.POINTER(ct.c_void_p))[0] = ct.cast(obj, ct.c_void_p)
            return 0

        with patch.object(ct, "windll") as libs, patch.object(ct, "WinDLL") as load:
            libs.ole32.CoCreateInstance.side_effect = create
            load.return_value.GetDesktopWindow.return_value = 0
            self.assertEqual(native._read_clock(device), RATE)
            self.assertEqual(requested, [3, 9, 13, 2])
            requested.clear()
            with self.assertRaisesRegex(RuntimeError, "通道数量"):
                native._read_clock(replace(device, outputs=("1", "2")))
            self.assertEqual(requested, [3, 9, 2])

    def test_enable_asio_before_import_then_restore(self):
        before = os.environ.get("SD_ENABLE_ASIO")
        with patch.dict(os.environ, {"CHUNCHONG_WASAPI_ONLY": "0"}), \
                patch.dict(sys.modules), patch.object(windows.sys, "platform", "win32"), \
                patch.object(windows.importlib, "import_module") as imp:
            sys.modules.pop("sounddevice", None)
            imp.side_effect = lambda name: (name, os.environ.get("SD_ENABLE_ASIO"))
            self.assertEqual(windows._initialize(), ("sounddevice", "1"))
        self.assertEqual(os.environ.get("SD_ENABLE_ASIO"), before)
