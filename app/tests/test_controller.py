import io
import hashlib
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

from app.library import Library, wave_frames
from app.tests.test_library import import_sample, publish_pair, silent, workspace


class OfflinePlayer:
    """No PortAudio import or hardware calls; mimic load/seek/pause transitions."""
    def __init__(self):
        self.state = dict(playing=False, position=0, duration=0, inst=1, vocals=1, backing=0, has_backing=False,
                          output_id=None, left=1, right=2, input_id=None, input_channel=None,
                          peaks=[0, 0, 0], error="")
        self.refreshed = False

    def status(self):
        return dict(self.state)

    def load(self, instrumental, vocals=None, backing=None, *, gain=1.0):
        path = Path(instrumental)
        assert path.is_absolute()
        if backing:
            source = path.parent/"harmony" if (path.parent/"harmony").exists() else path.parent
            lead = "vocals.wav" if source.parent.name=="shared" else "lead.wav"
            assert path.name=="instrumental.wav" and Path(vocals)==source/lead
            assert Path(backing)==source/"backing.wav"
            assert wave_frames(path)==wave_frames(Path(vocals))==wave_frames(Path(backing))
            assert gain == (.73 if source!=path.parent else 1.0)
        elif vocals:
            assert path.name == "instrumental.wav" and Path(vocals).name == "vocals.wav"
            assert wave_frames(path) == wave_frames(Path(vocals))
        else:
            assert path.name == "original.wav"
        if not backing:
            assert gain == 1
        self.state.update(duration=wave_frames(path) / 48000, position=0, playing=False,
                          has_backing=bool(backing))

    def seek(self, seconds):
        self.state["position"] = seconds

    def mix(self, inst, vocals, backing=None):
        if not self.state["has_backing"]:
            assert backing in (None, 0)
            backing = 0
        self.state.update(inst=inst, vocals=vocals, backing=vocals if backing is None else backing)

    def devices(self):
        self.refreshed = True
        return dict(warning="", devices=[dict(id="offline", name="离线测试", api="ASIO",
                                               inputs=["1"], outputs=["1", "2"], rate=48000)])

    def configure(self, output_id, left, right, input_id=None, input_channel=None):
        if not self.refreshed or output_id != "offline":
            raise ValueError("需先手动刷新设备")
        self.state.update(output_id=output_id, left=left, right=right, input_id=input_id,
                          input_channel=input_channel, playing=False)

    def play(self):
        if not self.state["output_id"]:
            raise RuntimeError("请选择输出设备")
        self.state["playing"] = True

    def pause(self):
        self.state["playing"] = False

    def close(self):
        self.pause()


def wait_for_idle(app):
    limit = time.monotonic() + 5
    while time.monotonic() < limit:
        state = app.state()
        if not state["job"] or state["job"]["error"]:
            return state
        time.sleep(.01)
    raise AssertionError("worker timeout")


class ControllerTest(unittest.TestCase):
    def setUp(self):
        from app.controller import Controller
        self.root = workspace(self)
        self.lib = Library(self.root)
        sample = self.root / "input.wav"
        sample.write_bytes(silent())
        self.song = import_sample(self.lib, sample)
        self.source = self.lib.source(self.song)
        self.folder = self.lib.folder(self.song)
        self.started = threading.Event()
        self.release = threading.Event()
        self.engine = OfflinePlayer()
        self.app = Controller(self.lib, self.engine, self.runner)
        self.addCleanup(self.app.close)
        self.addCleanup(self.release.set)

    def runner(self, args):
        self.started.set()
        if not self.release.wait(4):
            raise RuntimeError("测试超时")
        if args[:-1] == [str(self.root / ".venv-r2/Scripts/python.exe"), "-B", "-X", "utf8",
                         "-m", "separation", "--input", str(self.source), "--out"]:
            target = Path(args[-1])
            if not target.is_relative_to(self.root) or target == self.folder:
                raise ValueError("分离结果必须先在隔离目录校验")
            publish_pair(target, source_hash=hashlib.sha256(self.source.read_bytes()).hexdigest())
        elif (args[1:8] == ["-B", "-X", "utf8", "-m", "dsp", "pitch", "--dir"]
              and args[9:] == ["--semitones", "-2"]):
            publish_pair(Path(args[8]), -2)
        elif args[1:-1] == ["-B", "-X", "utf8", "-m", "dsp", "melody", "--dir"]:
            target = Path(args[-1])
            assert target != self.folder and (target/"vocals.wav").is_file()
            (target / "melody.json").write_text(json.dumps(
                dict(version=1, duration=0.1, notes=[], curve=[])), encoding="utf8")
        else:
            raise ValueError("未按约定调用外部任务")

    def do(self, action, **args):
        return self.app.action(dict(action=action, **args))

    def test_refresh_recognizes_external_results_without_starting_or_seeking(self):
        s = self.app.state()
        self.assertEqual((s["mode"], s["song"], s["player"]["vocals"]), ("original", self.song, 0))
        self.do("seek", seconds=0.06)
        publish_pair(self.folder)
        publish_pair(self.folder, -3)
        s = self.app.state()
        self.assertEqual(s["songs"][0]["keys"], [0, -3])
        self.assertEqual(s["player"]["position"], 0.06)
        self.assertFalse(self.engine.refreshed)
        s = self.do("pitch", semitones=-3)
        self.assertEqual((s["key"], s["mode"], s["job"]), (-3, "stems", None))
        self.assertFalse(s["player"]["playing"])
        self.assertEqual(s["player"]["position"], 0.06)
        s = self.do("select", id=self.song)
        self.assertEqual((s["key"], s["mode"], s["player"]["position"]), (0, "stems", 0))
        self.assertFalse(self.started.is_set())

    def test_route_and_mix_persist_without_auto_device_discovery(self):
        from app.controller import Controller
        publish_pair(self.folder)
        self.do("select", id=self.song)
        self.app.devices()
        self.do("configure", output_id="offline", left=2, right=1)
        self.assertTrue(self.do("play")["player"]["playing"])
        self.assertFalse(self.do("pause")["player"]["playing"])
        self.do("mix", inst=0.65, vocals=0.4)
        after = OfflinePlayer()
        again = Controller(Library(self.root), after, self.runner)
        self.addCleanup(again.close)
        player = again.state()["player"]
        self.assertEqual((player["inst"], player["vocals"]), (0.65, 0.4))
        self.assertFalse(after.refreshed)
        self.assertFalse(player["playing"])
        self.assertEqual(again.devices()["saved_route"]["left"], 2)

    def test_original_stays_audible_without_overwriting_saved_stem_mix(self):
        from app.controller import Controller
        publish_pair(self.folder)
        self.do("select", id=self.song)
        self.do("mix", inst=0, vocals=1)
        data = silent(2400)
        s = self.app.ingest("未分轨.wav", io.BytesIO(data), len(data))
        self.assertEqual((s["mode"], s["player"]["inst"], s["player"]["vocals"]),
                         ("original", 1, 0))
        self.do("mix", inst=0.2, vocals=0)
        p = self.do("select", id=self.song)["player"]
        self.assertEqual((p["inst"], p["vocals"]), (0, 1))
        again = Controller(Library(self.root), OfflinePlayer(), self.runner)
        self.addCleanup(again.close)
        p = again.state()["player"]
        self.assertEqual((p["inst"], p["vocals"]), (0, 1))

    def test_rejects_invalid_actions_before_touching_worker(self):
        for payload in [{"action":"pitch","semitones":True},{"action":"pitch","semitones":7},
                        {"action":"melody"}, {"action":"seek","seconds":float("nan")},
                        {"action":"mix","inst":1.2,"vocals":0}, {"action":"mix","inst":True,"vocals":0},
                        {"action":"select","id":".."}, {"action":"seek"}, {"action":"run"},
                        {"action":"separate","input":"other"}, [], None]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.app.action(payload)
        self.assertFalse(self.started.is_set())

    def test_one_worker_and_preserve_position_after_completion(self):
        from app.controller import Busy
        self.do("seek", seconds=0.05)
        self.assertEqual(self.do("separate")["job"]["song"], self.song)
        self.assertTrue(self.started.wait(2))
        with self.assertRaises(Busy):
            self.do("separate")
        self.release.set()
        s = wait_for_idle(self.app)
        self.assertIsNone(s["job"])
        self.assertEqual(s["mode"], "stems")
        self.assertEqual(s["player"]["position"], 0.05)
        self.do("pitch", semitones=-2)
        self.assertEqual(wait_for_idle(self.app)["key"], -2)
        self.do("melody")
        s = wait_for_idle(self.app)
        self.assertTrue(s["songs"][0]["melody"])
        self.assertFalse(s["player"]["playing"])

    def test_job_never_hijacks_later_song_selection(self):
        publish_pair(self.folder)
        self.do("pitch", semitones=-2)
        self.assertTrue(self.started.wait(2))
        data = silent(2400)
        selected = self.app.ingest("另一首.wav", io.BytesIO(data), len(data))["song"]
        self.release.set()
        s = wait_for_idle(self.app)
        self.assertNotEqual(selected, self.song)
        self.assertEqual((s["song"], s["mode"], s["key"]), (selected, "original", 0))
        self.assertEqual(next(x for x in s["songs"] if x["id"] == self.song)["keys"], [0, -2])

    def test_failed_job_allows_retry(self):
        publish_pair(self.folder)
        self.release.set()
        self.do("pitch", semitones=4)
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.do("pitch", semitones=-2)
        self.assertIsNone(wait_for_idle(self.app)["job"])

    def test_upgrade_preserves_source_and_archives_previous_derivatives(self):
        publish_pair(self.folder, model={"file":"Kim_Vocal_2.onnx"})
        publish_pair(self.folder, -2)
        (self.folder/"melody.json").write_text("legacy", encoding="utf8")
        (self.folder/"user-notes").write_text("keep", encoding="utf8")
        before = (self.folder/"original.wav").read_bytes()
        self.assertEqual(self.app.state()["separation_model"], "Kim Mel-Band RoFormer")
        self.assertFalse(self.app.state()["songs"][0]["ready"])
        self.assertTrue(self.do("separate")["job"])
        self.release.set()
        new = wait_for_idle(self.app)
        self.assertIsNone(new["job"])
        self.assertEqual(new["songs"][0]["keys"], [0])
        self.assertFalse(new["songs"][0]["melody"])
        self.assertEqual(self.source.read_bytes(), silent())
        self.assertEqual((self.folder/"original.wav").read_bytes(), before)
        self.assertTrue((self.folder/"user-notes").exists())
        self.assertFalse((self.folder/"pitch").exists() or (self.folder/"melody.json").exists())
        archives = list((self.root/"work").rglob("melody.json"))
        self.assertEqual(len(archives), 1)
        self.assertEqual(archives[0].read_text(encoding="utf8"), "legacy")
        self.assertTrue((archives[0].parent/"pitch/-2/render.json").is_file())
        self.assertIsNone(self.do("separate")["job"])
        self.do("melody")
        self.assertTrue(wait_for_idle(self.app)["songs"][0]["melody"])
        self.assertTrue(Library(self.root).songs()[0]["melody"])

    def test_wrong_processor_output_and_changed_source_do_not_overwrite(self):
        publish_pair(self.folder, model={"id":"legacy"})
        keep = (self.folder/"separation.json").read_bytes()
        self.app.runner = lambda args: publish_pair(Path(args[-1]), model={"id":"legacy"},
            source_hash=hashlib.sha256(self.source.read_bytes()).hexdigest())
        self.do("separate")
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual((self.folder/"separation.json").read_bytes(), keep)
        self.source.write_bytes(silent(400))
        self.app.runner = self.runner
        self.release.set()
        self.do("separate")
        self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertFalse(self.started.is_set())
        self.assertEqual((self.folder/"separation.json").read_bytes(), keep)

    def test_failed_second_stem_move_restores_legacy_files(self):
        publish_pair(self.folder, model=dict(id="legacy"))
        publish_pair(self.folder, -2)
        (self.folder/"melody.json").write_bytes(b"retained")
        def snapshot():
            return {p.relative_to(self.folder):p.read_bytes() for p in self.folder.rglob("*") if p.is_file()}
        before = snapshot()
        rename = Path.rename
        def fail_vocal(path, dst):
            if path.parent.name.startswith("separate-") and dst == self.folder/"vocals.wav":
                raise OSError("simulated locked file")
            return rename(path, dst)
        self.release.set()
        with patch.object(Path,"rename",fail_vocal):
            self.do("separate")
            self.assertTrue(wait_for_idle(self.app)["job"]["error"])
        self.assertEqual(snapshot(),before)
