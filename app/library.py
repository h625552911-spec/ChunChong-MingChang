"""File-backed private catalog. Only public song fields cross the HTTP boundary."""
from functools import lru_cache
import hashlib
from itertools import combinations
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import struct
import tempfile
from typing import BinaryIO, NamedTuple

from separation.kim_spec import MODEL
from . import lyrics_store, share_library
from .audio import FORMATS, RATE, decode, wave_frames

SONG_ID = re.compile(r"song-[0-9a-f]{24}")
MAX_UPLOAD = 512 * 1024 * 1024
MAX_SHARED_UPLOAD = share_library.MAX_SHARED_UPLOAD
STEMS = ("instrumental.wav", "vocals.wav")
TRIO = ("instrumental.wav", "lead.wav", "backing.wav")
HARMONY_MODEL = "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813"
HARMONY_CONFIG = "b35077d94861f068097cce1a5e54633c055e7dcc2613eade4e4dc7c7c9c3f48b"
HARMONY_PIPELINE = "karaoke-kim-fp32-4x-k19.9-v1"
PITCH_ENGINE = "Signalsmith Stretch"
PITCH_PRESET = "signalsmith-stretch-1.4.0-karaoke-v1"


def write_json(path: Path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     delete=False, suffix=".tmp") as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def child(root: Path, *parts: str) -> Path:
    """Use only canonical children, including on Windows with junctions."""
    path = root.joinpath(*parts)
    if not path.is_relative_to(root) or path.resolve() != path:
        raise ValueError("不允许访问曲库或界面外的路径")
    return path


def upload_suffix(name: str, *, allow_shared=False) -> str:
    if (not isinstance(name, str) or not 1 <= len(name) <= 200 or name.startswith(".")
            or name.strip() != name or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name)
            or PureWindowsPath(name).is_reserved() or not name.isprintable()):
        raise ValueError("请提供合法的单个音频文件名，不含路径")
    suffix = Path(name).suffix.lower()
    if suffix not in FORMATS and not (allow_shared and suffix in share_library.SUFFIXES):
        raise ValueError("暂不支持该音频格式")
    return suffix


def _stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


@lru_cache(maxsize=512)
def _frames(path, stamp):
    return wave_frames(path, float_only=True)


@lru_cache(maxsize=512)
def _sha256(path, stamp):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


@lru_cache(maxsize=256)
def _marker(path, stamp):
    if stamp[1] > 512 * 1024:
        raise ValueError("发布记录异常")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("发布记录格式不符")
    for field in ("manifest_sha256", "manifest_data_sha256"):
        if field in data:
            content = {k:v for k,v in data.items() if k != field}
            raw = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if hashlib.sha256(raw.encode("utf8")).hexdigest() != data[field]:
                raise ValueError("发布记录校验不符")
    return data


def digest(path):
    return _sha256(path, _stamp(path))


def pair_paths(folder, key=0):
    if key:
        folder = child(folder, "pitch", str(key))
    return tuple(child(folder, name) for name in STEMS)


INVALID_CACHE = (OSError, ValueError, struct.error, KeyError, TypeError, AttributeError,
                 RecursionError, OverflowError)


def _check_wav(path, frames, expected):
    stamp = _stamp(path)
    if _frames(path, stamp) != frames or _sha256(path, stamp) != expected or _stamp(path) != stamp:
        raise ValueError("音轨文件与发布记录不一致")


def _check_peaks(peaks, names, *, gain=1., full_mix="sum"):
    """Check every subset reported by the processors, before any user faders."""
    expected = {"+".join(subset) for n in range(1, len(names)) for subset in combinations(names,n)}
    expected.add(full_mix)
    if (not isinstance(peaks, dict) or peaks.keys() != expected
            or any(type(v) not in (float,int) or not 0 <= v*gain <= 10**(-1/20)
                   for v in peaks.values())):
        raise ValueError("音轨组合的峰值记录异常")


def _check_stems(report, paths, frames):
    if (type(report["frames"]) is not int or report["frames"] != frames
            or report.get("sample_rate", RATE) != RATE or report.get("channels", 2) != 2
            or report.get("format", "float32") != "float32"):
        raise ValueError("分轨格式或帧数与登记不一致")
    hashes = {}
    for path in paths:
        item = report["stems"][path.stem]
        if item.get("frames", frames) != frames or item.get("file", path.name) != path.name:
            raise ValueError("分轨记录的文件名或帧数不符")
        _check_wav(path, frames, item["sha256"])
        hashes[path.name] = item["sha256"]
    return hashes


def verify_pair(folder, entry, key=0):
    """At zero always validate Kim's pair, the source of both melody and harmony."""
    if entry.get("shared"):
        raise ValueError("演唱文件不是 Kim 原调分轨")
    if key:
        return _verify_render(folder, entry, key, _layout(folder, entry))
    marker = child(folder, "separation.json")
    stamp = _stamp(marker)
    report = _marker(marker, stamp)
    model = report["model"]
    if (model["id"] != MODEL["id"] or model["sha256"] != MODEL["sha256"]
            or model.get("config_sha256",MODEL["config_sha256"]) != MODEL["config_sha256"]):
        raise ValueError("双轨不是当前默认 Kim 模型的结果")
    if report["source"]["sha256"] != entry["sha256"]:
        raise ValueError("分离记录未对应当前原件")
    hashes = _check_stems(report, pair_paths(folder), entry["frames"])
    if stamp != _stamp(marker):
        raise ValueError("读取时双轨发布记录发生变化")
    return hashes


def _harmony(folder, entry, pair):
    base = child(folder, "harmony")
    marker = child(base, "report.json")
    stamp = _stamp(marker)
    report = _marker(marker, stamp)
    gain, source = report["playback_gain"], report["input"]
    if (report["model_sha256"] != HARMONY_MODEL
            or report.get("model", {}).get("sha256", HARMONY_MODEL) != HARMONY_MODEL
            or report.get("model", {}).get("config_sha256", HARMONY_CONFIG) != HARMONY_CONFIG
            or report.get("config_sha256", HARMONY_CONFIG) != HARMONY_CONFIG
            or type(gain) not in (float, int) or not 0 < gain <= 1):
        raise ValueError("和声模型或播放增益不符")
    if (source.get("file", "vocals.wav") != "vocals.wav" or source["sha256"] != pair["vocals.wav"]
            or source["instrumental_sha256"] != pair["instrumental.wav"]
            or source["separation_json_sha256"] != digest(child(folder, "separation.json"))
            or source.get("kim_sha256", MODEL["sha256"]) != MODEL["sha256"]
            or source.get("source_sha256", entry["sha256"]) != entry["sha256"]
            or source.get("opus_sha256", entry["sha256"]) != entry["sha256"]
            or source.get("frames", entry["frames"]) != entry["frames"]):
        raise ValueError("和声输入与当前 Kim 分轨不符")
    if "pipeline" in report:
        sep = child(folder, "separation.json")
        decoded = _marker(sep, _stamp(sep))["source"]["decoded_f32le_sha256"]
        if (report["pipeline"] != HARMONY_PIPELINE or report["schema_version"] != 1
                or "manifest_sha256" not in report or "playback" not in report
                or source["decoded_f32le_sha256"] != decoded or source["kim_sha256"] != MODEL["sha256"]
                or source["source_sha256"] != entry["sha256"]):
            raise ValueError("和声处理版本或原曲来源不符")
    if "playback" in report:
        db = report["playback"]["gain_db"]
        if type(db) not in (float, int) or not math.isfinite(db) or gain != 10 ** (db / 20):
            raise ValueError("和声增益记录不符")
        names = tuple(Path(n).stem for n in TRIO)
        _check_peaks(report["playback"]["peak4"], names, gain=gain, full_mix="+".join(names))
    _check_stems(report, [child(base, name) for name in TRIO[1:]], entry["frames"])
    checksum = _sha256(marker, stamp)
    if stamp != _stamp(marker):
        raise ValueError("读取时和声报告发生变化")
    return report, checksum


def verify_harmony(folder, entry):
    return _harmony(folder, entry, verify_pair(folder, entry))[0]


class Layout(NamedTuple):
    paths: tuple
    hashes: dict
    gain: float
    harmony_sha: str | None


def _layout(folder, entry):
    pair = verify_pair(folder, entry)
    try:
        report, sha = _harmony(folder, entry, pair)
    except INVALID_CACHE:
        # Incomplete or stale harmony must not prevent playback of the valid Kim pair.
        return Layout(pair_paths(folder), pair, 1., None)
    paths = (child(folder, TRIO[0]), *(child(folder, "harmony", n) for n in TRIO[1:]))
    hashes = {TRIO[0]: pair[TRIO[0]], **{p.name:report["stems"][p.stem]["sha256"] for p in paths[1:]}}
    return Layout(paths, hashes, report["playback_gain"], sha)


def _verify_render(folder, entry, key, layout):
    if type(key) is not int or not -6 <= key <= 6 or not key:
        raise ValueError("调号无效")
    target = child(folder, "pitch", str(key))
    marker = child(target, "render.json")
    stamp = _stamp(marker)
    report = _marker(marker, stamp)
    identity = report["input"]
    gain = report["gain_db"]
    if (identity["preset"] != PITCH_PRESET or type(identity["semitones"]) is not int
            or identity["semitones"] != key or type(identity["frames"]) is not int
            or identity["frames"] != entry["frames"]
            or identity["sha256"] != layout.hashes or identity.get("harmony_sha256") != layout.harmony_sha
            or type(gain) not in (int, float) or not math.isfinite(gain) or gain > 0):
        raise ValueError("变调引擎、输入、调号或增益不匹配")
    if "peaks_4x" in report or "manifest_data_sha256" in report:
        if "manifest_data_sha256" not in report:
            raise ValueError("变调记录缺失完整性校验")
        _check_peaks(report["peaks_4x"], tuple(layout.hashes))
    if ("separation_json_sha256" in identity and
            identity["separation_json_sha256"] != digest(child(folder,"separation.json"))):
        raise ValueError("变调所用的分离记录已变化")
    if "melody_sha256" in identity:
        path = child(folder, "melody.json")
        melody_sha = digest(path) if path.is_file() else None
        if identity["melody_sha256"] != melody_sha:
            raise ValueError("变调所用的旋律已变化")
    outputs = report["outputs"]
    if not isinstance(outputs, dict) or outputs.keys() != layout.hashes.keys():
        raise ValueError("变调输出声部分配不匹配")
    for name, expected in outputs.items():
        _check_wav(child(target,name), entry["frames"], expected)
    if stamp != _stamp(marker):
        raise ValueError("读取时变调记录发生变化")
    return outputs


@lru_cache(maxsize=16)
def _melody(path, stamp, duration):
    if stamp[1] > 16 * 1024 * 1024:
        raise ValueError("旋律数据过大")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(raw, dict) or raw.get("version") != 1 or
            not isinstance(raw.get("notes"), list) or not isinstance(raw.get("curve"), list)
            or type(raw.get("duration")) not in (int, float)
            or not math.isclose(raw["duration"], duration, abs_tol=0.02)):
        raise ValueError("旋律数据格式或长度不符")
    # Publish only the fields UI needs, never paths or diagnostics embedded by tools.
    try:
        result = dict(version=1, duration=raw["duration"],
                      notes=[dict(start=float(n["start"]), end=float(n["end"]), midi=int(n["midi"]))
                             for n in raw["notes"]],
                      curve=[[float(t), float(p)] for t, p in raw["curve"]])
        json.dumps(result, allow_nan=False)
        return result
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError("旋律数据格式不符") from exc


def melody_proof(folder, entry):
    source = verify_pair(folder, entry)["vocals.wav"]
    return dict(model_sha256=MODEL["sha256"], vocals_sha256=source,
                sha256=digest(child(folder, "melody.json")))


def verified_melody(folder, entry):
    path = child(folder, "melody.json")
    stamp = _stamp(path)
    if entry.get("melody_cache") != melody_proof(folder, entry):
        raise ValueError("旋律与当前人声不匹配")
    result = _melody(path, stamp, entry["frames"] / RATE)
    if _stamp(path) != stamp:
        raise ValueError("读取时旋律发生变化")
    return result


class Library:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.base = child(self.root, "library")
        self.base.mkdir(exist_ok=True)
        self.entries = {}
        for path in sorted(self.base.iterdir()):
            if not SONG_ID.fullmatch(path.name) or not path.is_dir():
                continue
            meta = child(self.base, path.name, "song.json")
            if meta.is_file():
                item = json.loads(meta.read_text(encoding="utf-8"))
                if item["id"] != path.name or type(item["frames"]) != int or item["frames"] <= 0:
                    raise ValueError("歌曲登记信息不完整")
                self.entries[path.name] = item

    def folder(self, song):
        if not isinstance(song, str) or song not in self.entries:
            raise ValueError("曲库中没有这首歌")
        return child(self.base, song)

    def source(self, song):
        folder = self.folder(song)
        if self.entries[song].get("shared"):
            raise ValueError("演唱文件没有可重新分离的音频原件")
        value = self.entries[song]["source"]
        if not re.fullmatch(r"source\.[a-z0-9]+", value):
            raise ValueError("原件登记路径无效")
        return child(folder, value)

    def ingest(self, name: str, stream: BinaryIO, length: int):
        suffix = upload_suffix(name, allow_shared=True)
        if suffix in share_library.SUFFIXES:
            return share_library.ingest(self, stream, length)
        if type(length) is not int or not 0 < length <= MAX_UPLOAD:
            raise ValueError("文件大小须在 1 字节到 512 MiB 之间")
        with tempfile.TemporaryDirectory(dir=self.base, prefix=".upload-") as tmp:
            stage = Path(tmp)
            source = stage / ("source" + suffix)
            sha = hashlib.sha256()
            with source.open("xb") as target:
                while length:
                    block = stream.read(min(length, 256 * 1024))
                    if not block:
                        raise ValueError("上传未完成，请重试")
                    sha.update(block)
                    target.write(block)
                    length -= len(block)
            digest = sha.hexdigest()
            for existing in self.entries.values():
                if not existing.get("shared") and existing["sha256"] == digest:
                    return existing["id"]
            song = "song-" + digest[:24]
            destination = child(self.base, song)
            if destination.exists():
                raise ValueError("库内目录冲突，未覆盖")
            frames, tags = decode(source, stage)
            title = " ".join(tags.get("title", "").split())[:200] or Path(name).stem
            artist = " ".join(tags.get("artist", "").split())[:200]
            item = dict(id=song, title=title, artist=artist, frames=frames, rate=RATE,
                        source=source.name, sha256=digest)
            write_json(stage / "song.json", item)
            stage.rename(destination)
            self.entries[song] = item
            return song

    def playback(self, song, key):
        folder, entry = self.folder(song), self.entries[song]
        if entry.get("shared"):
            return share_library.playback(folder, entry, key)
        layout = _layout(folder, entry)
        if not key:
            return layout.paths, layout.gain
        _verify_render(folder, entry, key, layout)
        target = child(folder, "pitch", str(key))
        return tuple(child(target, name) for name in layout.hashes), 1.

    def tracks(self, song, key):
        return self.playback(song, key)[0]

    def aligned(self, song, key):
        try:
            if self.entries[song].get("shared"):
                self.playback(song, key)
                return True
            verify_pair(self.folder(song), self.entries[song], key)
            return True
        except INVALID_CACHE:
            return False

    def melody(self, song):
        try:
            if self.entries[song].get("shared"):
                return share_library.melody(self.folder(song), self.entries[song])
            return verified_melody(self.folder(song), self.entries[song])
        except INVALID_CACHE as exc:
            raise FileNotFoundError("尚未生成与当前人声匹配的旋律") from exc

    def _workspace(self):
        work = child(self.root, "work", "r5", "app")
        work.mkdir(parents=True, exist_ok=True)
        return work

    def _backup(self, song):
        backups = child(self._workspace(), "cache-backup")
        backups.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=song+"-", dir=backups))

    def analyse(self, song, run):
        folder, entry = self.folder(song), self.entries[song]
        source = verify_pair(folder, entry)["vocals.wav"]
        path = child(folder, "melody.json")
        meta = child(folder, "song.json")
        if path.exists() and not path.is_file():
            raise ValueError("旋律文件路径冲突")
        previous = _stamp(path) if path.exists() else None
        with tempfile.TemporaryDirectory(dir=self._workspace(), prefix="melody-") as tmp:
            stage = Path(tmp)
            vocal = child(stage, "vocals.wav")
            shutil.copyfile(child(folder, "vocals.wav"), vocal)
            run(stage)
            ready = child(stage, "melody.json")
            _melody(ready, _stamp(ready), entry["frames"]/RATE)
            if (digest(vocal) != source or verify_pair(folder,entry)["vocals.wav"] != source
                    or previous != (_stamp(path) if path.exists() else None)
                    or child(folder, path.name) != path or child(folder, meta.name) != meta
                    or json.loads(meta.read_text(encoding="utf8")) != entry):
                raise ValueError("分析期间原调人声、旋律或登记信息发生变化")
            proof = dict(model_sha256=MODEL["sha256"], vocals_sha256=source, sha256=digest(ready))
            updated = dict(entry, melody_cache=proof)
            backup = None
            if previous is not None:
                backup = self._backup(song) / path.name
                path.rename(backup)
            try:
                ready.rename(path)
                try:
                    verified_melody(folder, updated)
                    write_json(meta, updated)
                except BaseException:
                    path.rename(ready)
                    raise
            except BaseException:
                if backup is not None:
                    backup.rename(path)
                raise
            self.entries[song] = updated

    def separate(self, song, run):
        folder, entry, source = self.folder(song), self.entries[song], self.source(song)
        if digest(source) != entry["sha256"]:
            raise ValueError("原件已变化，未覆盖旧结果")
        with tempfile.TemporaryDirectory(dir=self._workspace(), prefix="separate-") as tmp:
            stage = Path(tmp)
            run(stage)
            if digest(source) != entry["sha256"]:
                raise ValueError("分离期间原件已变化")
            try:
                verify_pair(stage, entry)
            except INVALID_CACHE as exc:
                raise ValueError("分离结果未通过当前 Kim 模型、来源和双轨校验") from exc
            # The processor never writes into the library. Retain all old
            # derivatives together, including keys which may have identical lengths.
            old = [child(folder, n) for n in ("separation.json", *STEMS, "harmony", "pitch",
                                              "melody.json", "dsp_report.json")]
            if any(source.is_relative_to(p) or (p.exists() and source.samefile(p)) for p in old):
                raise ValueError("原件占用处理结果路径，已取消发布")
            saved, installed = [], []
            try:
                if any(p.exists() for p in old):
                    backup = self._backup(song)
                    for p in old:
                        if p.exists():
                            p.rename(backup / p.name)
                            saved.append(p)
                for name in (*STEMS, "separation.json"):
                    target = folder / name
                    (stage / name).rename(target)
                    installed.append(target)
                verify_pair(folder, entry)
            except BaseException:
                for p in reversed(installed):
                    p.rename(stage / p.name)
                for p in reversed(saved):
                    (backup / p.name).rename(p)
                raise

    def derive(self, song, key, run):
        """Render in a private copy. Here None means harmony, never pitch zero."""
        if key is not None and (type(key) is not int or not key or not -6 <= key <= 6):
            raise ValueError("请选择非零整数半音")
        folder, entry = self.folder(song), self.entries[song]
        if entry.get("shared"):
            raise ValueError("演唱文件不能重新分轨或生成新调号")
        layout = _layout(folder, entry)
        relative = ("harmony",) if key is None else ("pitch", str(key))
        target = child(folder, *relative)
        names = {"report.json", *TRIO[1:]} if key is None else {"render.json", *STEMS, *TRIO}

        def snapshot(directory):
            if not directory.exists():
                return None
            values = {}
            for p in directory.iterdir():
                if p.name not in names or not child(directory, p.name).is_file():
                    raise ValueError("结果目录中有其他文件，已保留原目录")
                values[p.name] = _stamp(p)
            return values

        previous = snapshot(target)
        with tempfile.TemporaryDirectory(dir=self._workspace(), prefix="process-") as tmp:
            stage = Path(tmp) / song
            stage.mkdir()
            inputs = [child(folder, name) for name in (*STEMS,"separation.json")]
            if key is None:
                inputs.append(child(folder, "original.wav"))
            else:
                if layout.harmony_sha:
                    inputs.extend((*layout.paths[1:],child(folder,"harmony","report.json")))
                if child(folder,"melody.json").is_file():
                    verified_melody(folder, entry)
                    inputs.append(child(folder, "melody.json"))
            stamps = {src:_stamp(src) for src in inputs}
            for src in inputs:
                copy = stage / src.relative_to(folder)
                copy.parent.mkdir(exist_ok=True)
                shutil.copyfile(src, copy)
            run(stage)

            def verify(base):
                if key is None:
                    verify_harmony(base, entry)
                else:
                    verify_pair(base, entry, key)

            try:
                verify(stage)
            except INVALID_CACHE as exc:
                raise ValueError("新生成的音轨或报告校验失败，旧文件已保留") from exc
            ready = child(stage, *relative)
            expected = names if key is None else {"render.json", *layout.hashes}
            if snapshot(ready).keys() != expected:
                raise ValueError("新生成的文件与所需音轨不一致")
            if (any(_stamp(src) != stamp for src, stamp in stamps.items())
                    or _layout(folder, entry) != layout or child(folder, *relative) != target
                    or snapshot(target) != previous):
                raise ValueError("处理期间输入或目标发生变化，请重试")
            target.parent.mkdir(exist_ok=True)
            backup = None
            if previous is not None:
                backup = self._backup(song) / target.name
                target.rename(backup)
            try:
                ready.rename(target)
                try:
                    verify(folder)
                except BaseException:
                    target.rename(ready)
                    raise
            except BaseException:
                if backup is not None:
                    backup.rename(target)
                raise

    def cover(self, song):
        folder = self.folder(song)
        if self.entries[song].get("shared"):
            return share_library.cover(folder, self.entries[song])
        return child(folder, "cover.jpg")

    def export_song(self, song, keys, codec, target):
        return share_library.export_song(self, song, keys, codec, Path(target))

    def alignment_source(self, song):
        """Snapshot the original-key reference and provenance for the async job."""
        folder, entry = self.folder(song), self.entries[song]
        metadata = child(folder, "song.json")
        if json.loads(metadata.read_text(encoding="utf8")) != entry:
            raise ValueError("歌曲登记已变化，请重新加载曲库")
        if entry.get("shared"):
            keys = share_library.available(folder, entry)
            if not keys:
                raise ValueError("演唱文件没有可用于歌词对齐的音轨")
            key = 0 if 0 in keys else keys[0]
            audio = self.tracks(song, key)[1]
            return audio, (_stamp(audio), digest(audio), digest(metadata), ("shared", key))
        try:
            layout = _layout(folder, entry)
        except INVALID_CACHE:
            audio = child(folder, "original.wav")
            provenance = None
        else:
            audio = layout.paths[1]  # lead for a valid trio, otherwise original Kim vocals
            provenance = digest(child(folder, "separation.json")), layout.harmony_sha
        if wave_frames(audio) != entry["frames"]:
            raise ValueError("原调音轨与歌曲时长不符")
        return audio, (_stamp(audio), digest(audio), digest(metadata), provenance)

    def info(self, song):
        folder = self.folder(song)
        entry = self.entries[song]
        shared = entry.get("shared") is True
        keys, layout = [], None
        if shared:
            keys = share_library.available(folder, entry)
        else:
            try:
                layout = _layout(folder, entry)
            except INVALID_CACHE:
                pass
        if layout:
            keys.append(0)
            try:
                pitch = child(folder, "pitch")
                candidates = sorted(int(p.name) for p in pitch.iterdir()
                                    if re.fullmatch(r"-?[1-6]", p.name))
            except (OSError, ValueError):
                candidates = []
            for key in candidates:
                try:
                    _verify_render(folder, entry, key, layout)
                    keys.append(key)
                except INVALID_CACHE:
                    continue
        try:
            self.melody(song)
            melody = True
        except (OSError, ValueError, RecursionError):
            melody = False
        try:
            summary = lyrics_store.summary(folder, entry)
            revision = summary["lyrics_revision"] if summary["lyrics"] else ""
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
            revision = ""  # An unreadable lyric document must not block transport.
        try:
            has_cover = self.cover(song).is_file()
        except (OSError, ValueError):
            has_cover = False
        harmony = (any(entry["shared_tracks"][str(k)]["backing"] for k in keys)
                   if shared else bool(layout and layout.harmony_sha))
        return dict(id=song, title=entry["title"], artist=entry["artist"], shared=shared,
                    duration=entry["frames"] / RATE, ready=bool(keys), keys=keys,
                    melody=melody, harmony=harmony,
                    lyrics=bool(revision), lyrics_revision=revision,
                    cover=has_cover)

    def songs(self):
        return [self.info(song) for song in sorted(self.entries)]
