"""An actual FFmpeg decode inside an isolated library, without audio devices."""
import hashlib
import io
import json
import struct
from pathlib import Path
import tempfile
import unittest
import wave

KIM = dict(id="kim-mel-band-roformer",
           sha256="87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e")
PRESET = "signalsmith-stretch-1.4.0-karaoke-v1"
HARMONY = "1de20d459332fe8869aeb01327a31df0032262706e1365114e852dc271779813"


def silent(frames=4800, rate=48000, channels=2, width=3):
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setparams((channels, width, rate, 0, "NONE", ""))
        out.writeframes(b"\0" * channels * width * frames)
    return data.getvalue()


def workspace(case):
    parent = Path(__file__).resolve().parents[2] / "work/r8/app/tests"
    parent.mkdir(exist_ok=True, parents=True)
    tmp = tempfile.TemporaryDirectory(dir=parent)
    case.addCleanup(tmp.cleanup)
    return Path(tmp.name)


def floating(value=0., frames=4800):
    body = struct.pack("<ff", value, value) + bytes(8 * (frames-1))
    return (b"RIFF" + struct.pack("<I",36+len(body)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH",16,3,2,48000,384000,8,32) +
            b"data" + struct.pack("<I",len(body)) + body)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def publish_harmony(folder):
    out = folder / "harmony"
    out.mkdir(exist_ok=True)
    data = dict(frames=4800, model_sha256=HARMONY, playback_gain=.73,
                input=dict(sha256=sha(folder/"vocals.wav"), instrumental_sha256=sha(folder/"instrumental.wav"),
                           separation_json_sha256=sha(folder/"separation.json")), stems={})
    for name, level in (("lead",.0625),("backing",.1875)):
        dest = out/(name+".wav")
        dest.write_bytes(floating(level))
        data["stems"][name] = {"sha256":sha(dest)}
    (out/"report.json").write_text(json.dumps(data),encoding="utf8")


def publish_pair(folder, key=0, *, marker=True, model=KIM, source_hash=None, trio=False):
    out = folder / "pitch" / str(key) if key else folder
    out.mkdir(parents=True, exist_ok=True)
    names = ["instrumental.wav", "lead.wav", "backing.wav"] if trio else ["instrumental.wav","vocals.wav"]
    for i, name in enumerate(names, 1):
        (out / name).write_bytes(floating(.125*i))
    if marker:
        hashes = {name:sha(out/name) for name in names}
        if key:
            source = {n:sha((folder/"harmony" if n in {"lead.wav","backing.wav"} else folder)/n)
                      for n in names}
            data = dict(input=dict(semitones=key, frames=4800, sha256=source,preset=PRESET),
                        outputs=hashes, gain_db=-3.25)
            if trio:
                data["input"]["harmony_sha256"] = sha(folder/"harmony/report.json")
            filename = "render.json"
        else:
            if source_hash is None:
                source_hash = json.loads((folder / "song.json").read_text(encoding="utf8"))["sha256"]
            data = dict(frames=4800, model=model, source={"sha256":source_hash},
                        stems={Path(n).stem: dict(sha256=h) for n, h in hashes.items()})
            filename = "separation.json"
        (out / filename).write_text(json.dumps(data), encoding="utf8")


def bind_fixture(lib, song):
    folder = lib.folder(song)
    entry = lib.entries[song]
    entry["melody_cache"] = dict(
        model_sha256=KIM["sha256"],
        vocals_sha256=hashlib.sha256((folder / "vocals.wav").read_bytes()).hexdigest(),
        sha256=hashlib.sha256((folder / "melody.json").read_bytes()).hexdigest())
    (folder / "song.json").write_text(json.dumps(entry), encoding="utf8")


def import_sample(lib, source):
    with source.open("rb") as stream:
        return lib.ingest(source.name, stream, source.stat().st_size)


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.root = workspace(self)
        self.source = self.root / "本地 [只读] 试样.wav"
        self.source.write_bytes(silent(4410, 44100))

    def test_import_uses_decoded_duration_and_never_overwrites(self):
        from app.library import Library, wave_frames
        lib = Library(self.root)
        song = import_sample(lib, self.source)
        folder = lib.folder(song)
        marker = folder / "vocals.wav"
        marker.write_bytes(b"reserved")
        stamp = (folder / "original.wav").stat().st_mtime_ns
        self.assertEqual(import_sample(lib, self.source), song)
        self.assertEqual((folder / "original.wav").stat().st_mtime_ns, stamp)
        self.assertEqual(marker.read_bytes(), b"reserved")
        self.assertEqual(self.source.read_bytes(), silent(4410, 44100))
        self.assertEqual(wave_frames(folder / "original.wav"), 4800)
        self.assertGreaterEqual((folder / "original.wav").stat().st_size, 4800 * 2 * 4)
        again = Library(self.root)
        self.assertEqual(again.source(song), folder / "source.wav")
        self.assertEqual(again.songs(), [dict(id=song, title=self.source.stem,
            artist="", duration=0.1, ready=False, keys=[], melody=False, cover=False,
            harmony=False, lyrics=False, lyrics_revision="", shared=False)])
        again.entries[song]["source"] = str(self.source)
        with self.assertRaises(ValueError):
            again.source(song)
        self.assertEqual((folder / "original.wav").stat().st_mtime_ns, stamp)

    def test_import_is_content_addressed_private_and_idempotent(self):
        from app.library import Library
        lib = Library(self.root)
        data = silent()
        id_ = lib.ingest("曲名 [01].wav", io.BytesIO(data), len(data))
        self.assertEqual(lib.ingest("换名.wav", io.BytesIO(data), len(data)), id_)
        self.assertEqual(len(lib.songs()), 1)
        self.assertEqual(lib.songs()[0]["title"], "曲名 [01]")
        self.assertTrue(lib.source(id_).is_relative_to(self.root / "library" / id_))
        self.assertEqual(lib.source(id_).read_bytes(), data)
        self.assertNotIn("source", lib.songs()[0])
        self.assertNotIn(hashlib.sha256(data).hexdigest(), str(lib.songs()))

    def test_unsafe_or_truncated_upload_leaves_no_song(self):
        from app.library import Library
        lib = Library(self.root)
        for name in ["../evil.wav", r"part\bad.wav", "CON.wav", "a:b.wav", "x.wAv ",
                     "a\nb.wav", "x.m3u", ".hidden.wav", "c.\0.wav"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                lib.ingest(name, io.BytesIO(silent()), len(silent()))
        with self.assertRaises(ValueError):
            lib.ingest("ok.wav", io.BytesIO(silent()), len(silent()) + 4)
        playlist = b"#EXTM3U\nfile:///etc/private\n"
        with self.assertRaises(ValueError):
            lib.ingest("bad.wav", io.BytesIO(playlist), len(playlist))
        self.assertEqual(lib.songs(), [])

    def test_rescans_only_complete_aligned_pairs_and_melody(self):
        from app.library import Library
        lib = Library(self.root)
        song = import_sample(lib, self.source)
        folder = lib.folder(song)
        (folder / "instrumental.wav").write_bytes(silent())
        for bad in [silent(4799), silent(4801), silent(width=2), silent(rate=44100),
                    silent(channels=1), silent()[:-1]]:
            (folder / "vocals.wav").write_bytes(bad)
            self.assertFalse(lib.songs()[0]["ready"])
        publish_pair(folder)
        self.assertEqual(lib.songs()[0]["keys"], [0])
        publish_pair(folder, -3, marker=False)
        self.assertEqual(lib.songs()[0]["keys"], [0])
        for key in [-3, 2, 8]:
            publish_pair(folder, key)
        (folder / "melody.json").write_text('{"version":1,', encoding="utf8")
        self.assertFalse(lib.songs()[0]["melody"])
        (folder / "melody.json").write_text(
            '{"version":1,"duration":0.1,"notes":[],"curve":[]}', encoding="utf8")
        self.assertFalse(lib.songs()[0]["melody"])
        bind_fixture(lib, song)
        actual = lib.songs()[0]
        self.assertTrue(actual["ready"])
        self.assertEqual(actual["keys"], [0, -3, 2])
        self.assertTrue(actual["melody"])
        with (folder / "pitch" / "2" / "vocals.wav").open("r+b") as f:
            f.seek(-1, 2)
            f.write(b"\x01")
        self.assertEqual(lib.songs()[0]["keys"], [0, -3])
        (folder / "pitch" / "-3" / "render.json").write_text("{}", encoding="utf8")
        self.assertEqual(lib.songs()[0]["keys"], [0])

    def test_wrong_model_source_or_melody_never_reuses_derived_audio(self):
        from app.library import Library
        lib = Library(self.root)
        song = import_sample(lib, self.source)
        folder = lib.folder(song)
        publish_pair(folder)
        publish_pair(folder, 3)
        melody = folder / "melody.json"
        melody.write_text('{"version":1,"duration":0.1,"notes":[],"curve":[[0,53]]}', encoding="utf8")
        bind_fixture(lib, song)
        for bad in [{}, dict(file="Kim_Vocal_2.onnx",sha256="ce"*32),
                    dict(KIM, id="legacy"), dict(KIM, sha256="a"*64)]:
            publish_pair(folder, model=bad)
            with self.subTest(model=bad):
                info = lib.info(song)
                self.assertFalse(info["ready"] or info["keys"] or info["melody"])
                self.assertFalse(lib.aligned(song, 3))
                with self.assertRaises(FileNotFoundError):
                    lib.melody(song)
        publish_pair(folder, source_hash="1"*64)
        self.assertFalse(lib.info(song)["ready"])
        publish_pair(folder)
        self.assertTrue(lib.info(song)["melody"])
        melody.write_text('{"version":1,"duration":0.1,"notes":[],"curve":[[0,54]]}', encoding="utf8")
        self.assertFalse(lib.info(song)["melody"])
        self.assertTrue(self.source.is_file())
