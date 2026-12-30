"""Explicit play is the only automatic path to route discovery."""
import json
from unittest import TestCase
from unittest.mock import patch

from app.controller import Controller
from app.library import Library, write_json
from app.tests.test_controller import OfflinePlayer
from app.tests.test_library import import_sample, publish_pair, silent, workspace


class FakeDevice(OfflinePlayer):
    def __init__(self):
        super().__init__()
        self.events = []
        self.available = dict(id="offline", name="模拟输出", api="ASIO", rate=48000,
                              outputs=["左路","右路"],inputs=["测试输入"])

    def devices(self):
        self.events.append("scan")
        self.refreshed = True
        return {"devices":[self.available]}

    def configure(self, **args):
        self.events.append("apply")
        super().configure(**args)

    def play(self):
        self.events.append("play")
        super().play()


class RouteTest(TestCase):
    def setUp(self):
        self.root = workspace(self)
        self.lib = Library(self.root)
        source = self.root/"input.wav"
        source.write_bytes(silent())
        self.song = import_sample(self.lib, source)
        publish_pair(self.lib.folder(self.song))
        self.path = self.lib.base/"settings.json"
        self.route = dict(output_id="offline", left=2, right=1, input_id="offline", input_channel=1)
        self.legacy = dict(configure=self.route, mix=dict(inst=.8,vocals=.14), other=dict(keep=True))
        write_json(self.path,self.legacy)

    def open(self):
        self.engine = FakeDevice()
        self.control = Controller(self.lib, self.engine)
        self.addCleanup(self.control.close)
        return self.control.state()

    def do(self, op, **args):
        return self.control.action({"action":op,**args})

    def test_restore_only_on_explicit_play_and_keep_per_song_mix(self):
        before = self.path.stat().st_mtime_ns
        state = self.open()
        self.assertIsNone(state["player"]["output_id"])
        self.assertIsNone(state["player"]["input_id"])
        self.assertEqual(state["saved_route"]["left"],2)
        self.assertIsNone(state["saved_route"]["left_name"])
        self.assertEqual(self.path.stat().st_mtime_ns,before)
        self.do("seek",seconds=.05)
        self.do("pause")
        self.do("select",id=self.song)
        self.do("mix",inst=.4,vocals=.6)
        self.assertEqual(self.engine.events,[])
        state = self.do("play")
        self.assertEqual(self.engine.events,["scan","apply","play"])
        self.assertEqual(state["saved_route"]["left_name"],"右路")
        self.assertEqual(state["saved_route"]["input_channel_name"],"测试输入")
        self.assertEqual(state["player"]["input_id"],"offline")
        self.do("pause")
        self.do("play")
        self.assertEqual(self.engine.events,["scan","apply","play","play"])
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(saved["other"],self.legacy["other"])
        self.assertEqual(saved["configure"],self.route)
        self.assertEqual(saved["mix_by_song"][self.song]["pair"]["vocals"],.6)
        after = self.open()
        self.assertEqual(self.engine.events,[])
        self.assertEqual(state["saved_route"],after["saved_route"])
        self.assertEqual(after["player"]["vocals"],.6)
        self.assertIsNone(after["player"]["output_id"])

    def test_changed_endpoint_or_channel_fails_closed_and_manual_apply_replaces(self):
        self.open()
        self.do("play")
        before = self.path.read_bytes()
        for modification in [dict(id="other"),dict(name="其他设备"),dict(outputs=["new","pair"]),
                             dict(inputs=[])]:
            with self.subTest(change=modification):
                self.open()
                self.engine.available.update(modification)
                with self.assertRaisesRegex(RuntimeError,"手动刷新"):
                    self.do("play")
                self.assertEqual(self.engine.events,["scan"])
                self.assertFalse(self.control.state()["player"]["playing"])
                self.assertEqual(self.path.read_bytes(),before)
        self.open()
        self.engine.available["outputs"] = ["新左","新右"]
        found = self.control.devices()
        self.assertEqual(found["saved_route"]["left_name"],"右路")
        state = self.do("configure",output_id="offline",left=1,right=2)
        self.assertEqual(state["saved_route"]["left_name"],"新左")
        self.assertIsNone(state["saved_route"]["input_id"])
        self.assertEqual(self.engine.events,["scan","apply"])
        self.do("play")
        self.assertEqual(self.engine.events,["scan","apply","play"])

    def test_missing_settings_or_song_cannot_trigger_scan(self):
        write_json(self.path,{})
        self.assertIsNone(self.open()["saved_route"])
        with self.assertRaises(RuntimeError):
            self.do("play")
        self.assertEqual(self.engine.events,["play"])
        self.lib.entries.clear()
        write_json(self.path,self.legacy)
        self.open()
        with self.assertRaises(ValueError):
            self.do("play")
        self.assertFalse(self.engine.events)

    def test_failed_persistence_does_not_change_saved_route_or_play(self):
        self.open()
        before = self.path.read_bytes()
        with patch("app.controller.write_json",side_effect=OSError("denied")):
            with self.assertRaisesRegex(RuntimeError,"保存"):
                self.do("play")
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.engine.events,["scan","apply"])
        self.assertEqual(self.control.settings,self.legacy)
