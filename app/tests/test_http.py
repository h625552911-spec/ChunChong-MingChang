from http.client import HTTPConnection
import json
from pathlib import Path
import threading
import unittest
from urllib.parse import quote

from app.controller import Controller
from app.library import Library, MAX_UPLOAD
from app.tests.test_controller import OfflinePlayer, wait_for_idle
from app.tests.test_library import bind_fixture, publish_harmony, publish_pair, silent, workspace


def launch(case):
    from app.server import LocalServer
    case.root = workspace(case)
    ui = case.root / "web"
    ui.mkdir()
    (ui / "index.html").write_text("本地首页", encoding="utf8")
    (ui / "private.html").write_text("private", encoding="utf8")
    case.control = Controller(Library(case.root), OfflinePlayer(),
                              lambda args: case.fail("unexpected task"))
    case.addCleanup(case.control.close)
    case.server = LocalServer(case.control, 0)
    case.addCleanup(case.server.server_close)
    case.port = case.server.server_port
    case.origin = f"http://127.0.0.1:{case.port}"
    case.thread = threading.Thread(target=case.server.serve_forever, args=(.02,), daemon=True)
    case.thread.start()
    case.addCleanup(case.thread.join, 3)
    case.addCleanup(case.server.shutdown)


class HttpTest(unittest.TestCase):
    def setUp(self):
        launch(self)

    def request(self, path, *, body=None, headers=None, code=200):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        if isinstance(body, (dict,list)):
            body = json.dumps(body).encode()
            headers = {"Content-Type":"application/json", **(headers or {})}
        try:
            conn.request("GET" if body is None else "POST", path, body, headers or {})
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, code, (path, data[:200]))
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            if response.getheader("Content-Type").startswith("application/json"):
                data = json.loads(data)
            if code >= 400:
                self.assertTrue(data["error"])
            return data
        finally:
            conn.close()

    def test_import_cover_melody_and_actions_share_one_instance(self):
        self.assertEqual(self.request("/").decode(), "本地首页")
        self.assertIsNone(self.request("/api/state")["song"])
        self.request("/api/action", body={"action":"play"}, code=400)
        state = self.request("/api/import?name=" + quote("试曲 [A].wav"), body=silent(),
                             headers={"Content-Type":"application/octet-stream", "Origin":self.origin})
        song = state["song"]
        self.assertEqual(state["songs"][0]["title"], "试曲 [A]")
        self.assertNotIn(str(self.root), str(state))
        self.assertFalse(state["player"]["playing"])
        self.request("/api/action", body={"action":"seek","seconds":0.035})
        self.assertEqual(self.request("/api/state")["player"]["position"], 0.035)
        self.request("/api/action", body={"action":"play"}, code=409)
        self.request("/api/devices")
        self.request("/api/action", body=dict(action="configure", output_id="offline",
                                               left=1, right=2, input_id=None, input_channel=None))
        self.assertTrue(self.request("/api/action", body={"action":"play"})["player"]["playing"])
        self.assertFalse(self.request("/api/action", body={"action":"pause"})["player"]["playing"])
        base = f"/api/song/{song}/"
        self.request(base+"melody", code=404)
        self.request(base+"cover", code=404)
        folder = self.control.library.folder(song)
        (folder / "cover.jpg").write_bytes(b"\xff\xd8test")
        self.assertEqual(self.request(base+"cover"), b"\xff\xd8test")
        (folder / "melody.json").write_text(json.dumps(
            dict(version=1, duration=.1, notes=[], curve=[[0,62.7]], internal="secret")), encoding="utf8")
        self.request(base+"melody", code=404)
        publish_pair(folder)
        bind_fixture(self.control.library, song)
        self.assertEqual(self.request(base+"melody"),
                         dict(version=1, duration=.1, notes=[], curve=[[0,62.7]]))

    def test_no_cross_origin_or_local_file_access(self):
        for headers in [{"Origin":"null"}, {"Origin":"http://localhost:17861"},
                        {"Host":"outside.test"}, {"Sec-Fetch-Site":"cross-site"},
                        {"Referer":"https://outside.test/"}]:
            self.request("/api/devices", headers=headers, code=403)
            self.request("/api/action", body={"action":"pause"}, headers=headers, code=403)
        self.assertFalse(self.control.engine.refreshed)
        for path in ["/private.html","/../README.md","/%2e%2e/library/settings.json",
                     "/api/song/../cover", "/api/song/song-000000000000000000000000/source", "/app/__main__.py",
                     "/work/app/processor.log", "/library/song-000000000000000000000000/original.wav"]:
            self.request(path, code=404)
        self.request("/api/stop", body={}, code=403)
        self.assertIsNone(self.request("/api/state")["song"])

    def test_harmony_and_backing_validate_before_worker_or_settings_changes(self):
        def act(action, code=200, **kwargs):
            return self.request("/api/action",body=dict(action=action, **kwargs),code=code)

        first = self.request("/api/import?name=local.wav", body=silent(),
                             headers={"Content-Type":"application/octet-stream"})
        self.assertFalse(first["player"]["has_backing"])
        self.assertEqual(first["pitch_engine"], "Signalsmith Stretch")
        act("harmony", 400)
        publish_pair(self.control.library.folder(first["song"]))
        act("select",id=first["song"])
        act("harmony",400,path="outside")
        act("mix",400,inst=.1,vocals=.1,backing=.1)
        self.assertFalse((self.root/"library/settings.json").exists())
        self.control.runner = lambda cmd: publish_harmony(Path(cmd[-1]))
        self.assertTrue(act("harmony")["job"])
        self.assertIsNone(wait_for_idle(self.control)["job"])
        current = self.request("/api/state")
        self.assertTrue(current["player"]["has_backing"] and current["songs"][0]["harmony"])
        self.assertEqual(current["mode"], "stems")
        act("mix",inst=.1,vocals=.2,backing=.3)
        for bad in (None, True, -1, 1.01, "0.6"):
            act("mix",400,inst=.1,vocals=.1,backing=bad)
        self.assertEqual(self.request("/api/state")["player"]["backing"], .3)
        self.assertEqual(act("mix",inst=0,vocals=.8)["player"]["backing"], .8)
        for path in ("harmony/report.json", "harmony/lead.wav", "pitch/2/render.json"):
            self.request(f"/api/song/{first['song']}/{path}",code=404)

    def test_invalid_payload_does_not_reach_player_or_disk(self):
        raw = {"Content-Type":"application/octet-stream"}
        self.request("/api/action", body=b"{}", headers=raw, code=415)
        self.request("/api/action", body=b"{", headers={"Content-Type":"application/json"}, code=400)
        self.request("/api/import?name=x.wav", body=b"", code=415)
        for name in ["..%2Ffile.wav","abc%5Cfile.wav","bad.exe","bad.wav&name=again.wav","%00.wav"]:
            self.request("/api/import?name="+name, body=b"none", headers=raw, code=400)
        self.request("/api/import?name=too.wav", body=b"",
                     headers={**raw, "Content-Length":str(MAX_UPLOAD+1)}, code=413)
        self.assertEqual(self.request("/api/state")["songs"], [])
