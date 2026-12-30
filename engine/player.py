"""Sample-synchronous stereo transport, independent of device discovery."""

from __future__ import annotations

import math
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

RATE = 48_000
SILENCE = (0.0, 0.0, 0.0)
CEILING = 10 ** (-1 / 20)
FADE_FRAMES = RATE * 4 // 1000


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    api: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    rate: int
    index: int  # PortAudio indices are valid only for this enumeration
    clsid: str | None = None

    def public(self):
        return dict(id=self.id, name=self.name, api=self.api, rate=self.rate,
                    inputs=list(self.inputs), outputs=list(self.outputs))


@dataclass(frozen=True)
class Route:
    output: Device
    left: int
    right: int
    source: Device | None
    channel: int | None


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label}必须是有限数值")
    return float(value)


def _channel(value, channels, label):
    if type(value) is not int or not 1 <= value <= len(channels):
        raise ValueError(f"{label}通道无效，可选 1 到 {len(channels)}")
    return value


def _read(path):
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError("音轨需要绝对路径")
    try:
        with sf.SoundFile(path, mode="r") as f:
            if (f.format not in ("WAV", "WAVEX", "RF64") or
                    f.samplerate != RATE or f.channels != 2):
                raise ValueError(f"要求 48 kHz 双声道 WAV，实际为 {f.format} "
                                 f"{f.samplerate} Hz {f.channels} 声道")
            if f.subtype not in ("PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"):
                raise ValueError(f"不支持 WAV 编码 {f.subtype}")
            samples = f.read(dtype="float32", always_2d=True)
            if not len(samples) or len(samples) != f.frames:
                raise ValueError("音轨为空或解码不完整")
    except (sf.LibsndfileError, OSError) as exc:
        raise ValueError(f"读取音轨失败 {Path(path).name}，{exc}") from exc
    if not np.isfinite(samples).all():
        raise ValueError("音轨包含无效浮点样本")
    return samples


def _peak(samples):
    if not len(samples):
        return 0.0
    high, low = float(samples.max()), float(samples.min())
    return min(1.0, max(0.0, high, -low)) if math.isfinite(high + low) else 0.0


def _headroom(tracks, gain):
    # At any sample the loudest positive mix includes all positive terms
    # and no negative ones, and conversely for the most negative mix.
    # This bounds all 7 non-empty combinations and every intermediate gain.
    block = 65536
    high, low, temp = np.empty((3, min(block, len(tracks[0])), 2), np.float64)
    peak = 0.0
    for start in range(0, len(tracks[0]), block):
        part = slice(start, start + block)
        n = len(tracks[0][part])
        np.maximum(tracks[0][part], 0, out=high[:n])
        np.minimum(tracks[0][part], 0, out=low[:n])
        for track in tracks[1:]:
            np.maximum(track[part], 0, out=temp[:n])
            high[:n] += temp[:n]
            np.minimum(track[part], 0, out=temp[:n])
            low[:n] += temp[:n]
        peak = max(peak, float(high[:n].max()), -float(low[:n].min()))
    # The caller may already have measured a stricter true-peak trim.
    # Use the stricter value once. Preserve existing solo/dual behaviour.
    # An already scaled float32 cache may round the sum up by one ulp.
    limit = CEILING + 1.e-7 if len(tracks) == 3 else 1.0
    return CEILING / peak if peak * gain > limit else gain


class Engine:
    def __init__(self):
        # Serialize commands separately. The callback never waits for file I/O,
        # device calls or a control thread that is waiting for PortAudio.
        self._commands = threading.Lock()
        self._state = threading.Lock()
        self._audio = None
        self._closed = False
        self._devices = {}
        self._route = None
        self._tracks = ()
        self._frames = self._position = 0
        self._playing = False
        self._gains = (1.0, 1.0, 0.0)
        self._mixes = {0: self._gains}
        self._fades = np.empty((3, FADE_FRAMES + 1), dtype=np.float32)
        self._fade_pos = [FADE_FRAMES] * 3
        self._rendered = False
        self._trim = 1.0
        self._peaks = SILENCE
        self._error = ""
        self._buffer = np.empty((4096, 2), dtype=np.float32)
        self._scratch = np.empty_like(self._buffer)

    def _check(self):
        if self._closed:
            raise RuntimeError("播放引擎已关闭")

    def status(self):
        with self._state:
            r = self._route
            return dict(playing=self._playing, position=self._position / RATE,
                        duration=self._frames / RATE, inst=self._gains[0],
                        vocals=self._gains[1], backing=self._gains[2],
                        has_backing=len(self._tracks) == 3,
                        output_id=r.output.id if r else None,
                        left=r.left if r else 1, right=r.right if r else 2,
                        input_id=r.source.id if r and r.source else None,
                        input_channel=r.channel if r else None,
                        peaks=list(self._peaks), error=self._error)

    def devices(self):
        with self._commands:
            self._check()
            if self._playing:
                warning = "正在播放，显示上次枚举的设备。暂停后可重新刷新。"
            else:
                if self._audio is None:
                    from .windows import PortAudio
                    self._audio = PortAudio()
                old = self._route
                try:
                    items, warning = self._audio.enumerate()
                except Exception as exc:
                    items, warning = [], f"枚举设备失败，{exc}"
                # Do not let a duplicate stable ID silently select whichever
                # PortAudio index happened to be listed last.
                counts = Counter(d.id for d in items)
                self._devices = {d.id: d for d in items if counts[d.id] == 1}
                if len(counts) != len(self._devices):
                    warning = (warning + " 已跳过标识重复、无法区分的设备。").strip()
                route = None
                if old:
                    try:
                        route = self._validate(old.output.id, old.left, old.right,
                                               old.source.id if old.source else None,
                                               old.channel)
                        if (old.output.api != route.output.api or
                                old.output.name != route.output.name or
                                old.output.outputs != route.output.outputs or
                                (old.source and (old.source.api != route.source.api or
                                                 old.source.name != route.source.name or
                                                 old.source.inputs != route.source.inputs))):
                            raise ValueError("设备或通道布局已改变")
                    except ValueError:
                        route = None
                        warning = (warning + " 原设备或通道已变化，请重新选择。").strip()
                with self._state:
                    self._route = route
            return {"devices": [d.public() for d in self._devices.values()],
                    "warning": warning}

    def cached_devices(self):
        """A detached copy for explicit edits after restore. Never initialize a driver."""
        with self._commands:
            self._check()
            if self._devices:
                return {"devices": [d.public() for d in self._devices.values()]}
            return None

    def _validate(self, output_id, left, right, input_id, input_channel):
        def lookup(key, label):
            if not isinstance(key, str) or key not in self._devices:
                raise ValueError(f"请先刷新设备并选择有效的{label}设备")
            d = self._devices[key]
            # PortAudio ASIO advertises one supported rate, not the active
            # clock. Check the latter immediately before stream creation.
            if d.api == "WASAPI" and d.rate != RATE:
                raise ValueError(f"{label}设备 {d.name} 是 {d.rate} Hz，需要 48000 Hz")
            return d

        output = lookup(output_id, "输出")
        _channel(left, output.outputs, "左输出")
        _channel(right, output.outputs, "右输出")
        if left == right:
            raise ValueError("左右输出必须选择不同通道")
        source = None
        if input_id is None:
            if input_channel is not None:
                raise ValueError("关闭输入时，输入设备与通道须同时为空")
        else:
            source = lookup(input_id, "输入")
            _channel(input_channel, source.inputs, "输入")
            if source.api != output.api:
                raise ValueError("输入与输出须使用同一音频接口")
            if output.api == "ASIO" and output.id != source.id:
                raise ValueError("ASIO 输入与输出须为同一设备")
        return Route(output, left, right, source, input_channel)

    def configure(self, output_id, left, right, input_id=None, input_channel=None):
        with self._commands:
            self._check()
            route = self._validate(output_id, left, right, input_id, input_channel)
            self._pause()
            with self._state:
                self._route = route
                self._error = ""

    def load(self, instrumental, vocals=None, backing=None, *, gain=1.0):
        with self._commands:
            self._check()
            gain = _number(gain, "公共增益")
            if not 0 <= gain <= 1:
                raise ValueError("公共增益范围是 0 到 1")
            if backing is not None and vocals is None:
                raise ValueError("加载和声时必须同时提供主唱")
            tracks = [_read(instrumental)]
            for label, path in (("主唱" if backing is not None else "人声", vocals),
                                ("和声", backing)):
                if path is not None:
                    track = _read(path)
                    if len(track) != len(tracks[0]):
                        raise ValueError(f"音轨长度不一致，伴奏 {len(tracks[0])} 帧，"
                                         f"{label} {len(track)} 帧")
                    tracks.append(track)
            trim = _headroom(tracks, gain)
            # Validate and scan completely before stopping the previous song.
            self._pause()
            with self._state:
                self._tracks = tuple(tracks)
                self._trim = trim
                self._frames, self._position = len(tracks[0]), 0
                default = self._mixes[0]
                if len(tracks) == 3:
                    inst, voice, _ = self._mixes.get(2, default)
                    default = (inst, voice, voice)
                self._gains = self._mixes.setdefault(len(tracks), default)
                self._reset_fades()
                self._error = ""

    def _reset_fades(self):
        self._fade_pos[:] = [FADE_FRAMES] * 3
        self._rendered = False

    def mix(self, inst, vocals, backing=None):
        inst = _number(inst, "伴奏增益")
        vocals = _number(vocals, "人声增益")
        if backing is not None:
            backing = _number(backing, "和声增益")
        with self._commands, self._state:
            self._check()
            triple = len(self._tracks) == 3
            if backing is None:
                backing = vocals if triple else 0.0
            elif not triple and backing != 0:
                raise ValueError("当前未载入和声轨，和声增益只能为 0")
            gains = (inst, vocals, backing)
            if min(gains) < 0 or max(gains) > 1:
                raise ValueError("增益范围是 0 到 1")
            if triple and self._playing and self._rendered:
                # Prepare each ramp on the control thread. If a slider changes
                # again mid-ramp, continue from its last submitted sample.
                for i, target in enumerate(gains):
                    if target == self._gains[i]:
                        continue
                    cursor = self._fade_pos[i]
                    begin = (self._gains[i] * self._trim if cursor == FADE_FRAMES
                             else float(self._fades[i, cursor]))
                    self._fades[i] = np.linspace(begin, target * self._trim, FADE_FRAMES + 1)
                    self._fade_pos[i] = 0
            self._gains = gains
            self._mixes[len(self._tracks)] = gains

    def seek(self, seconds):
        seconds = _number(seconds, "播放位置")
        with self._commands:
            self._check()
            target = round(max(0.0, min(seconds, self._frames / RATE)) * RATE)
            if target == self._frames:
                self._pause()
            with self._state:
                self._position = target
                self._reset_fades()
                self._peaks = SILENCE

    def play(self):
        with self._commands:
            self._check()
            if self._playing:
                return
            if not self._frames:
                raise RuntimeError("请先加载音轨")
            if not self._route:
                raise RuntimeError("请先刷新设备并选择输出和左右通道")
            self._audio.stop()
            with self._state:
                previous = self._position
                if previous == self._frames:
                    self._position = 0
                self._reset_fades()
                self._playing = True
                self._error = ""
            try:
                self._audio.start(self._route, self._render, self._failed)
            except Exception as exc:
                message = f"启动音频失败，{exc}"
                with self._state:
                    self._playing = False
                    self._position = previous
                    self._peaks = SILENCE
                    self._error = message
                raise RuntimeError(message) from exc

    def _failed(self, message):
        with self._state:
            self._playing = False
            self._peaks = SILENCE
            self._error = message

    def _pause(self):
        # Let the device drain the already rendered samples before resuming
        # from the cursor. Never call stream.stop while holding _state.
        with self._state:
            self._playing = False
            self._peaks = SILENCE
        if self._audio is not None:
            self._audio.stop()

    def pause(self):
        with self._commands:
            self._check()
            self._pause()

    def close(self):
        with self._commands:
            if self._closed:
                return
            try:
                self._pause()
            finally:
                with self._state:
                    self._closed = True
                    self._tracks = ()
                    self._gains = self._mixes[0]
                    self._position = self._frames = 0
                    self._route = None
                self._devices.clear()
                if self._audio is not None:
                    self._audio.close()

    def _render(self, indata, outdata, warning=""):
        """Fill one host buffer. Return False when the host should drain it."""
        outdata.fill(0)
        with self._state:
            if not self._playing:
                return False
            r = self._route
            if warning:
                self._error = warning
            count = min(len(outdata), self._frames - self._position)
            # ASIO uses channel selectors. WASAPI opens the endpoint's shared
            # layout and leaves every unselected output at zero.
            asio = r.output.api == "ASIO"
            left, right = (0, 1) if asio else (r.left - 1, r.right - 1)
            mic = _peak(indata[:, 0 if asio else r.channel - 1]) if r.source else 0.0
            for offset in range(0, count, len(self._buffer)):
                size = min(len(self._buffer), count - offset)
                start = self._position + offset
                block = self._buffer[:size]
                block.fill(0)
                tmp = self._scratch[:size]
                for i, track in enumerate(self._tracks):
                    pos = self._fade_pos[i]
                    ramp = min(size, FADE_FRAMES - pos)
                    gain = self._gains[i] * self._trim
                    if not ramp and not gain:
                        continue
                    if ramp:
                        curve = self._fades[i, pos+1:pos+ramp+1, None]
                        np.multiply(track[start:start+ramp], curve, out=tmp[:ramp])
                        self._fade_pos[i] += ramp
                    if ramp < size:
                        np.multiply(track[start+ramp:start+size], gain, out=tmp[ramp:])
                    np.add(block, tmp, out=block)
                np.clip(block, -1.0, 1.0, out=block)
                outdata[offset:offset+size, left] = block[:, 0]
                outdata[offset:offset+size, right] = block[:, 1]
            self._position += count
            if count:
                self._rendered = True
            if self._position == self._frames:
                self._playing = False
                self._peaks = SILENCE
                return False
            self._peaks = _peak(outdata[:, left]), _peak(outdata[:, right]), mic
            return True
