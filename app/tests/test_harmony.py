"""Third-track discovery, per-song gain settings and offline worker integration."""
import hashlib
import io
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

from app.controller import Busy, Controller
from app.library import Library
from app.tests.test_controller import OfflinePlayer, wait_for_idle
from app.tests.test_library import import_sample, floating, publish_harmony, publish_pair, sha, silent, workspace


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def sealed(data, name):
    raw = json.dumps(data, sort_keys=True, separators=(",",":"), allow_nan=False)
    return {**data, name:hashlib.sha256(raw.encode()).hexdigest()}


def mix(state):
    p = state["player"]
    return p["inst"], p["vocals"], p["backing"]


class HarmonyTest(unittest.TestCase):
    def setUp(self):
        self.root = workspace(self)
        self.lib = Library(self.root)
        self.source = self.root / "seed.wav"
        self.source.write_bytes(silent())
        self.song = import_sample(self.lib, self.source)
        self.folder = self.lib.folder(self.song)
        self.settings = self.lib.base/"settings.json"
        self.calls = []
        self.start = threading.Event()
        self.resume = threading.Event()
        self.resume.set()

    def open(self, worker=None):
        app = Controller(self.lib, OfflinePlayer(), worker or self.run_task)
        self.addCleanup(app.close)
        self.addCleanup(self.resume.set)
        self.app = app
        return app.state()

    def run_task(self, cmd):
        self.start.set()
        self.calls.append(cmd)
        if not self.resume.wait(3):
            raise ValueError("测试超时")
        prefix = ["-B", "-X", "utf8", "-m"]
        if cmd[:5] == [str(self.root/".venv-r2/Scripts/python.exe"), *prefix]:
            if cmd[5:7] == ["separation.harmony","--dir"] and len(cmd)==8:
                publish_harmony(Path(cmd[7]))
                return
            if cmd[5:7] == ["separation","--input"] and cmd[8]=="--out":
                publish_pair(Path(cmd[9]), source_hash=sha(Path(cmd[7])))
                return
        if (cmd[:8] == [str(self.root/".venv-dsp/Scripts/python.exe"), *prefix, "dsp","pitch","--dir"]
                and cmd[9]=="--semitones"):
            d = Path(cmd[8])
            publish_pair(d, int(cmd[10]), trio=(d/"harmony/report.json").exists())
            return
        raise ValueError("wrong arguments")

    def do(self, action, **kwargs):
        return self.app.action(dict(action=action, **kwargs))

    def finish(self):
        state = wait_for_idle(self.app)
        self.assertIsNone(state["job"])
        return state

    def test_upload_kim_harmony_from_transposed_pair_and_cached_trio(self):
        self.open()
        raw = silent(rate=48000)
        other = bytearray(raw)
        other[-3] = 3
        uploaded = self.app.ingest("new.wav",io.BytesIO(other),len(other))
        sid = uploaded["song"]
        self.assertNotEqual(sid,self.song)
        with self.assertRaises(ValueError):
            self.do("harmony")
        self.assertTrue(self.do("separate")["job"])
        pair = self.finish()
        self.assertEqual(pair["pitch_engine"],"Signalsmith Stretch")
        self.assertEqual(pair["mode"], "stems")
        self.assertFalse(pair["player"]["has_backing"])
        self.do("mix",inst=.66,vocals=.31,backing=0)
        self.do("seek",seconds=.042)
        self.do("pitch",semitones=2)
        self.assertEqual(self.finish()["key"],2)
        self.do("harmony")
        trio = self.finish()
        self.assertIn("原调",trio["message"])
        self.assertTrue(trio["player"]["has_backing"])
        self.assertEqual(trio["key"],0)
        self.assertEqual(mix(trio),(.66,.31,.31))
        self.assertEqual(trio["player"]["position"],.042)
        self.assertEqual(self.lib.info(sid)["keys"], [0])
        self.assertTrue(self.lib.info(sid)["harmony"])
        self.do("mix",inst=.25,vocals=.55,backing=.85)
        self.do("pitch",semitones=2)
        shifted = self.finish()
        self.assertEqual(shifted["key"],2)
        self.assertEqual(mix(shifted),(.25,.55,.85))
        self.assertTrue(shifted["player"]["has_backing"])
        self.assertEqual(shifted["player"]["position"],.042)
        for name,args in [("harmony",{}), ("separate",{}), ("pitch",{"semitones":0}),
                          ("pitch",{"semitones":2})]:
            self.assertIsNone(self.do(name,**args)["job"])
        self.assertEqual(len(self.calls),4)
        self.assertFalse(self.app.engine.refreshed)

    def test_load_uses_only_valid_trio_and_old_mix_survives_without_startup_writes(self):
        publish_pair(self.folder)
        publish_harmony(self.folder)
        old = dict(mix=dict(inst=.7,vocals=.2), configure={"output_id":"offline","left":2,"right":1},
                   private={"untouched": True})
        save(self.settings,old)
        before = self.settings.stat().st_mtime_ns
        initial = self.open()
        self.assertEqual(mix(initial),(.7,.2,.2))
        self.assertEqual(self.settings.stat().st_mtime_ns,before)
        self.assertEqual(read(self.settings),old)
        self.assertEqual(mix(self.do("mix",inst=.5,vocals=.6)),(.5,.6,.6))
        self.assertEqual(mix(self.do("mix",inst=.9,vocals=.1,backing=.8)),(.9,.1,.8))
        self.assertEqual(read(self.settings)["configure"],old["configure"])
        self.assertEqual(read(self.settings)["private"],old["private"])
        raw = bytearray(silent())
        raw[-3] = 6
        other = self.app.ingest("other.wav",io.BytesIO(raw),len(raw))
        self.assertEqual(mix(other),(1,0,0))
        d = self.lib.folder(other["song"])
        publish_pair(d)
        self.assertEqual(mix(self.do("select",id=other["song"])),(.7,.2,0))
        self.do("mix",inst=0,vocals=1)
        publish_harmony(d)
        self.assertFalse(self.app.state()["player"]["has_backing"])
        self.assertTrue(self.do("harmony")["player"]["has_backing"])
        self.do("mix",inst=.5,vocals=.6,backing=.4)
        self.assertEqual(mix(self.do("select",id=self.song)),(.9,.1,.8))
        self.assertEqual(mix(self.open()),(.9,.1,.8))
        (d/"harmony/report.json").write_bytes(b"{}")
        self.assertEqual(mix(self.do("select",id=other["song"])), (0,1,0))
        for value in [None,True,.5,-1,float("nan"),1.2]:
            with self.subTest(backing=value), self.assertRaises(ValueError):
                self.do("mix",inst=1,vocals=.2,backing=value)

    def test_render_must_be_signalsmith_and_match_the_exact_layout(self):
        publish_pair(self.folder)
        publish_pair(self.folder,3)
        path = self.folder/"pitch/3/render.json"
        base = read(path)
        for preset in ["r3-4.0.0-centre-voiceF-pad250-4x-minus1-v1", None, "unknown"]:
            save(path,dict(base,input=dict(base["input"],preset=preset)))
            self.assertEqual(self.lib.info(self.song)["keys"],[0])
        save(path,base)
        self.assertEqual(self.lib.info(self.song)["keys"],[0,3])
        publish_harmony(self.folder)
        self.assertEqual(self.lib.info(self.song)["keys"],[0])
        publish_pair(self.folder,3,trio=True)
        self.assertEqual(self.lib.info(self.song)["keys"],[0,3])
        triple = read(path)
        for change in [dict(gain_db=float("nan")),dict(outputs=base["outputs"]),
                       dict(input=dict(triple["input"],harmony_sha256="0"*64)),
                       dict(input=dict(triple["input"],sha256=base["input"]["sha256"])),
                       dict(input=dict(triple["input"],semitones=-3))]:
            save(path,dict(triple,**change))
            self.assertEqual(self.lib.info(self.song)["keys"],[0])
        save(path,triple)
        (path.parent/"backing.wav").write_bytes(floating(.5))
        self.assertFalse(self.lib.aligned(self.song,3))

    def test_bad_harmony_falls_back_to_kim_without_stale_pitch(self):
        publish_pair(self.folder)
        publish_harmony(self.folder)
        publish_pair(self.folder, -1, trio=True)
        path = self.folder/"harmony/report.json"
        valid = read(path)
        changes = [dict(playback_gain=v) for v in [0,1.01,True,float("nan"),None]]
        changes.extend(dict(input=dict(valid["input"],**{name:"f"*64})) for name in
                       ("sha256","instrumental_sha256","separation_json_sha256"))
        changes.extend([dict(frames=123), dict(model_sha256="f"*64),dict(stems={})])
        for change in changes:
            with self.subTest(change=change):
                save(path,dict(valid,**change))
                info = self.lib.info(self.song)
                self.assertFalse(info["harmony"])
                self.assertTrue(info["ready"])
                self.assertEqual(info["keys"],[0])
        save(path,valid)
        self.assertTrue(self.lib.info(self.song)["harmony"])
        for data in (floating(.25), floating(.1875,4799), silent()):
            (path.parent/"backing.wav").write_bytes(data)
            self.assertFalse(self.lib.info(self.song)["harmony"])
        self.assertFalse(self.open()["player"]["has_backing"])

    def test_full_processor_reports_require_integrity_source_and_safe_peak_records(self):
        publish_pair(self.folder)
        sep_path = self.folder/"separation.json"
        sep = read(sep_path)
        sep["source"]["decoded_f32le_sha256"] = "4"*64
        save(sep_path, sep)
        publish_harmony(self.folder)
        h = self.folder/"harmony/report.json"
        record = read(h)
        record["input"].update(kim_sha256=sep["model"]["sha256"],
                               source_sha256=sep["source"]["sha256"],decoded_f32le_sha256="4"*64)
        names = ["instrumental","lead","backing","instrumental+lead","instrumental+backing",
                 "lead+backing","instrumental+lead+backing"]
        record.update(pipeline="karaoke-kim-fp32-4x-k19.9-v1", schema_version=1,
                      playback_gain=10**(-3/20), playback=dict(gain_db=-3,peak4=dict.fromkeys(names,.9)))
        valid = sealed(record, "manifest_sha256")
        save(h,valid)
        self.assertTrue(self.lib.info(self.song)["harmony"])
        for other in (record,dict(valid,playback_gain=.5),
                      sealed(dict(record,input=dict(record["input"],decoded_f32le_sha256="0"*64)),
                             "manifest_sha256"),
                      sealed(dict(record,playback=dict(gain_db=-3,peak4=dict.fromkeys(names,2))),
                             "manifest_sha256")):
            save(h,other)
            self.assertFalse(self.lib.info(self.song)["harmony"])
        save(h,valid)
        publish_pair(self.folder,-4,trio=True)
        f = self.folder/"pitch/-4/render.json"
        render = read(f)
        peaks = ["+".join(p+".wav" for p in n.split("+")) for n in names[:-1]] + ["sum"]
        render["peaks_4x"] = dict.fromkeys(peaks,.45)
        render["input"].update(melody_sha256=None, separation_json_sha256=sha(sep_path))
        full = sealed(render,"manifest_data_sha256")
        save(f,full)
        self.assertEqual(self.lib.info(self.song)["keys"],[0,-4])
        for other in (render,dict(full,gain_db=0),
                      sealed(dict(render,peaks_4x=dict.fromkeys(peaks,1.2)), "manifest_data_sha256"),
                      sealed(dict(render,peaks_4x={}), "manifest_data_sha256")):
            save(f,other)
            self.assertFalse(self.lib.aligned(self.song,-4))
        save(f,full)
        (self.folder/"melody.json").write_bytes(b"{}")
        self.assertFalse(self.lib.aligned(self.song,-4))

    def test_failed_worker_start_and_failed_publish_are_recoverable(self):
        publish_pair(self.folder)
        target = self.folder/"harmony"
        target.mkdir()
        old = target/"report.json"
        old.write_bytes(b"previous report")
        self.open()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("thread error")):
            with self.assertRaises(RuntimeError):
                self.do("harmony")
        self.assertIsNone(self.app.state()["job"])
        rename = Path.rename

        def fail(path, destination):
            if destination == target and "cache-backup" not in path.parts:
                raise PermissionError("locked")
            return rename(path, destination)

        with patch.object(Path, "rename", fail):
            self.do("harmony")
            self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual(old.read_bytes(),b"previous report")
        self.do("harmony")
        self.assertTrue(self.finish()["player"]["has_backing"])
        saved, = (self.root/"work/r5/app/cache-backup").rglob("harmony/report.json")
        self.assertEqual(saved.read_bytes(),b"previous report")

    def test_legacy_users_files_and_new_files_added_during_processing_are_preserved(self):
        publish_pair(self.folder)
        self.open()
        target = self.folder/"pitch/-2"
        target.mkdir(parents=True)
        private = target/"private.txt"
        private.write_bytes(b"preserve")
        self.do("pitch",semitones=-2)
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertFalse(self.calls)
        self.assertEqual(private.read_bytes(),b"preserve")
        self.resume.clear()
        self.do("harmony")
        self.assertTrue(self.start.wait(2))
        h = self.folder/"harmony"
        h.mkdir()
        (h/"report.json").write_bytes(b"parallel")
        self.resume.set()
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual((h/"report.json").read_bytes(),b"parallel")

    def test_melody_failed_processing_or_metadata_write_preserves_original_files(self):
        publish_pair(self.folder)
        old = self.folder/"melody.json"
        meta = self.folder/"song.json"
        old.write_bytes(b"old melody")
        before = (sha(old),sha(meta))

        def run(cmd):
            out = Path(cmd[-1])/"melody.json"
            save(out,dict(version=1,duration=.1,notes=[],curve=[]))
            if self.resume.is_set():
                raise RuntimeError("failed")

        self.open(run)
        self.do("melody")
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual((sha(old),sha(meta)),before)
        self.resume.clear()
        with patch("app.library.write_json",side_effect=OSError("locked")):
            self.do("melody")
            self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual((sha(old),sha(meta)),before)
        self.do("melody")
        self.assertTrue(self.finish()["songs"][0]["melody"])
        self.assertEqual(self.lib.melody(self.song)["notes"],[])

    def test_harmony_is_exclusive_and_completion_does_not_change_later_song(self):
        publish_pair(self.folder)
        self.open()
        self.resume.clear()
        self.do("harmony")
        self.assertTrue(self.start.wait(1))
        with self.assertRaises(Busy):
            self.do("pitch",semitones=-1)
        other = self.app.ingest("other.wav",io.BytesIO(silent(2400)),len(silent(2400)))
        self.resume.set()
        end = self.finish()
        self.assertEqual(end["song"],other["song"])
        self.assertEqual(end["mode"],"original")
        self.assertFalse(end["player"]["has_backing"])
        self.assertTrue(self.lib.info(self.song)["harmony"])

    def test_failed_harmony_or_pitch_keeps_inputs_and_old_files_intact(self):
        publish_pair(self.folder)
        publish_pair(self.folder,1)
        old = self.folder/"pitch/1/render.json"
        old.write_bytes(b"old pitch")
        (self.folder/"harmony").mkdir()
        (self.folder/"harmony/report.json").write_bytes(b"old harmony")
        def snapshot():
            return {p.relative_to(self.folder):sha(p) for p in self.folder.rglob("*") if p.is_file()}
        before = snapshot()
        def broken(args):
            d = Path(args[args.index("--dir")+1])
            if "pitch" in args:
                publish_pair(d,1)
            else:
                publish_harmony(d)
            raise RuntimeError("injected failure")
        self.open(broken)
        for name, args in (("harmony",{}),("pitch",{"semitones":1})):
            self.do(name,**args)
            self.assertTrue(wait_for_idle(self.app)["job"]["error"])
            self.assertEqual(snapshot(),before)

    def test_replacing_kim_archives_previous_harmony(self):
        publish_pair(self.folder, model={"id":"legacy"})
        publish_harmony(self.folder)
        report = self.folder / "harmony/report.json"
        signature = sha(report)
        self.open()
        self.do("separate")
        result = self.finish()
        self.assertFalse(report.exists())
        self.assertFalse(result["player"]["has_backing"])
        archived, = (self.root/"work/r5/app/cache-backup").rglob("harmony/report.json")
        self.assertEqual(sha(archived),signature)
