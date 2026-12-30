"""Isolated end-to-end HTTP tests for prepared imports, shared songs and exports."""
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote

from app import batch
from app.controller import Controller
from app.library import Library
from app.tests import test_http
from app.tests.test_controller import OfflinePlayer, wait_for_idle
from app.tests.test_library import publish_harmony, publish_pair, sha, silent

RAW = {"Content-Type":"application/octet-stream"}
HTML = "<!doctype html><html lang=zh>测试附件</html>".encode("utf8")


def packed(options,audio=None):
    data = json.dumps(options,ensure_ascii=False).encode()
    return len(data).to_bytes(4,"big")+data+(audio if audio is not None else silent())


class TransferTest(unittest.TestCase):
    request = test_http.HttpTest.request

    def setUp(self):
        test_http.launch(self)
        self.lib = self.control.library
        self.started, self.release = threading.Event(), threading.Event()
        self.release.set()
        self.addCleanup(self.release.set)
        self.calls = []
        self.filename = "测试 [1] × 本地演唱.html"
        self.batch = SimpleNamespace(parse_upload=batch.parse_upload,prepare=self.prepare,
                                     validate_export=batch.validate_export,export=self.export,
                                     BatchError=batch.BatchError)
        module = patch("app.controller.batch",self.batch)
        module.start()
        self.addCleanup(module.stop)

    def offline_processor(self,cmd):
        # Exercise the actual controller, batch, library and HTML codecs. Only
        # the model/DSP subprocesses and the physical player are test doubles.
        stage = cmd[6] if cmd[5]=="dsp" else cmd[5]
        self.calls.append(stage)
        if stage=="separation":
            publish_pair(Path(cmd[-1]),source_hash=sha(Path(cmd[7])))
        elif stage=="separation.harmony":
            publish_harmony(Path(cmd[-1]))
        elif stage=="melody":
            doc = dict(version=1,duration=.1,notes=[dict(start=.01,end=.08,midi=65)],
                       curve=[[.04,65.]])
            (Path(cmd[-1])/"melody.json").write_bytes(json.dumps(doc).encode())
        elif stage=="lyrics.alignment":
            assert Path(cmd[7]).name=="lead.wav"
            doc = json.loads(Path(cmd[9]).read_bytes())
            for i,row in enumerate(doc["lines"]):
                row.update(start=.05*i,end=.05*(i+1))
            result = dict(method="neural",lines=doc["lines"],warning="")
            Path(cmd[-1]).write_bytes(json.dumps(result).encode())
        elif stage=="pitch":
            folder = Path(cmd[8])
            publish_pair(folder,int(cmd[-1]),trio=(folder/"harmony").is_dir())
        else:
            raise AssertionError("unexpected task")

    def prepare(self,control,song,options,progress):
        self.calls.append(("prepare",song,options))
        progress("阶段一 · 处理伴奏")
        self.started.set()
        self.assertTrue(self.release.wait(5))
        folder = self.lib.folder(song)
        if not self.lib.info(song)["ready"]:
            publish_pair(folder)
        if options["harmony"]:
            publish_harmony(folder)
        for key in options["keys"]:
            publish_pair(folder,key,trio=options["harmony"])
        return "本地制作完成"

    def export(self,control,song,options,target,progress):
        self.calls.append(("export",song,options,target))
        progress("正在生成演唱文件")
        self.started.set()
        self.assertTrue(self.release.wait(5))
        self.assertFalse(target.exists())
        self.assertTrue(target.is_relative_to(self.root/"work/r8/app"))
        with target.open("xb") as f:
            f.write(HTML)
        return self.filename

    def submit(self,opts,code=200,name="曲目.wav",audio=None):
        return self.request("/api/prepare?name="+quote(name),headers=RAW,
                            body=packed(opts,audio),code=code)

    def send_export(self,song,opts,code=200):
        return self.request(f"/api/song/{song}/export",body=opts,code=code)

    def idle(self):
        result = wait_for_idle(self.control)
        self.assertIsNone(result["job"],result["job"])
        self.assertFalse(self.control.engine.refreshed)
        return result

    def test_prepare_default_mix_progress_exclusion_and_duplicate_retention(self):
        self.release.clear()
        state = self.submit({"harmony":True,"keys":[-3,3]})
        self.assertIsNone(state["export"])
        song = state["song"]
        self.assertEqual(state["mode"],"original")
        self.assertTrue(self.started.wait(1))
        in_progress = self.request("/api/state")
        self.assertIn("阶段一",in_progress["job"]["task"])
        self.assertEqual(in_progress["job"]["song"],song)
        self.submit({},409)
        self.send_export(song,{"keys":[0]},409)
        self.request("/api/action",body=dict(action="separate"),code=409)
        self.request(f"/api/song/{song}/lyrics",body=dict(op="save",revision="",text="标记"),code=409)
        self.request("/api/action",body=dict(action="seek",seconds=.065))
        self.release.set()
        done = self.idle()
        self.assertEqual(done["mode"],"stems")
        p = done["player"]
        self.assertEqual((p["inst"],p["vocals"],p["backing"],p["position"]),(1,0,1,.065))
        self.assertFalse(p["playing"])
        self.assertEqual(done["songs"][0]["keys"],[0,-3,3])
        self.assertFalse(done["songs"][0]["shared"])
        self.assertEqual(self.calls[0][2]["melody"],True)
        self.request("/api/action",body=dict(action="mix",inst=.2,vocals=.45,backing=.7))
        self.submit({})
        again = self.idle()
        self.assertEqual(len(again["songs"]),1)
        p = again["player"]
        self.assertEqual((p["inst"],p["vocals"],p["backing"]),(.2,.45,.7))
        self.assertEqual(again["message"],"本地制作完成")

    def test_play_between_two_stages_does_not_cancel_final_layout(self):
        def staged(control,song,options,progress):
            folder = self.lib.folder(song)
            publish_pair(folder)
            self.started.set()
            self.assertTrue(self.release.wait(5))
            publish_harmony(folder)
            return "就绪"
        self.release.clear()
        self.batch.prepare = staged
        self.submit(dict(harmony=True))
        self.assertTrue(self.started.wait(2))
        # The player has no device, so a user play attempt fails normally.
        # It must not prevent the subsequent three-track layout from loading.
        self.request("/api/action",body=dict(action="play"),code=409)
        self.release.set()
        self.assertTrue(self.idle()["player"]["has_backing"])

    def test_late_prepare_does_not_steal_selection_or_message(self):
        self.release.clear()
        pending = self.submit({})
        self.assertTrue(self.started.wait(1))
        other = self.request("/api/import?name=other.wav",headers=RAW,body=silent(2400))
        self.release.set()
        end = self.idle()
        self.assertNotEqual(pending["song"],end["song"])
        self.assertEqual(other["song"],end["song"])
        self.assertEqual(other["message"],end["message"])
        self.assertEqual(end["mode"],"original")

    def test_partial_prepare_failure_loads_available_tracks_and_allows_retry(self):
        def partial(control,song,options,progress):
            progress("正在处理旋律")
            publish_pair(self.lib.folder(song))
            raise batch.BatchError("旋律暂时无法处理，伴奏已保留")
        self.batch.prepare = partial
        self.submit({})
        failed = wait_for_idle(self.control)
        self.assertIn("旋律",failed["job"]["error"])
        self.assertEqual(failed["mode"],"stems")
        self.assertFalse(failed["player"]["playing"])
        self.batch.prepare = self.prepare
        self.submit({})
        self.idle()

    def test_export_is_attachment_by_registered_id_only_and_survives_switch(self):
        self.submit({})
        song = self.idle()["song"]
        self.release.clear()
        self.started.clear()
        pending = self.send_export(song,{"keys":[-2,0]})
        token = pending["job"]["export_id"]
        self.assertTrue(self.started.wait(1))
        self.request("/api/exports/"+token,code=404)
        self.send_export(song,{"keys":[0]},409)
        self.request(f"/api/song/{song}/lyrics",body=dict(op="save",revision="",text="标记"),code=409)
        other = self.request("/api/import?name=other.wav",headers=RAW,body=silent(2400))
        self.release.set()
        state = self.idle()
        self.assertEqual(state["song"],other["song"])
        self.assertEqual(state["message"],other["message"])
        public = state["export"]
        self.assertEqual(public,dict(id=token,song=song,filename=self.filename,bytes=len(HTML),
                                     keys=[-2,0],url="/api/exports/"+token))
        self.assertNotIn(str(self.root),str(state))
        link = public["url"]
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET",link)
            response = conn.getresponse()
            self.assertEqual(response.status,200)
            self.assertEqual(int(response.getheader("Content-Length")),len(HTML))
            self.assertEqual(response.read(),HTML)
            disposition = response.getheader("Content-Disposition")
            self.assertIn("attachment",disposition)
            self.assertIn("filename*=UTF-8''"+quote(self.filename,safe=""),disposition)
            self.assertEqual(response.getheader("X-Content-Type-Options"),"nosniff")
            self.assertIn("sandbox",response.getheader("Content-Security-Policy"))
        finally:
            conn.close()
        self.assertEqual(self.request(link),HTML)
        self.request(link,headers={"Origin":"https://outside.test"},code=403)
        self.request(link+"/anything",code=404)
        self.request("/api/exports/../../library/settings.json",code=404)
        self.request(link+"?path=other",code=404)
        self.request("/api/exports/"+"0"*len(token),code=404)
        exported = self.calls[-1][-1]
        exported.write_bytes(b"other")
        self.request(link,code=404)

    def test_export_failure_does_not_publish_user_paths_or_corrupt_last_export(self):
        self.submit({})
        song = self.idle()["song"]
        self.send_export(song,dict(keys=[0]))
        first = self.idle()["export"]
        def bad(control,song,options,target,progress):
            target.write_bytes(b"incomplete")
            raise RuntimeError("无法导出 "+str(self.root/"personal.txt"))
        self.batch.export = bad
        pending = self.send_export(song,dict(keys=[1]))
        failed = wait_for_idle(self.control)
        self.assertTrue(failed["job"]["error"])
        self.assertNotIn("personal.txt",str(failed))
        self.assertEqual(first,failed["export"])
        self.assertEqual(self.request(first["url"]),HTML)
        self.request("/api/exports/"+pending["job"]["export_id"],code=404)
        self.batch.export = self.export
        self.filename = "..\\name\r\nX-Unsafe: value.html"
        self.send_export(song,dict(keys=[1]))
        new = self.idle()["export"]
        self.assertNotEqual(new["id"],first["id"])
        self.assertNotIn("Unsafe",new["filename"])
        self.assertNotIn("\\",new["filename"])

    def test_downloads_stream_in_blocks_and_do_not_accumulate_in_memory(self):
        from app.transfer import BLOCK
        self.submit({})
        song = self.idle()["song"]
        registry = self.control.exports
        # A real multi-block response plus a series of independent attachments.
        artifacts = []
        for i in range(25):
            token, target = registry.reserve()
            target.write_bytes(b"a"*(2*BLOCK+7) if not i else bytes([i]))
            registry.publish(token,song,[0],self.filename)
            artifacts.append((token,target))
        original = registry.open
        sizes = []
        def bounded(token):
            stream, meta = original(token)
            read = stream.read
            def check(size=-1):
                sizes.append(size)
                return read(size)
            stream.read = check
            return stream,meta
        with patch.object(registry,"open",bounded):
            data = self.request("/api/exports/"+artifacts[0][0])
        self.assertEqual(data,b"a"*(2*BLOCK+7))
        self.assertEqual(sizes,[BLOCK,BLOCK,7])
        self.assertEqual(self.request("/api/exports/"+artifacts[-1][0]),bytes([24]))
        self.assertEqual(self.request("/api/exports/"+artifacts[8][0]),bytes([8]))
        private = artifacts[0][1].parent / "not-ours.html"
        private.write_bytes(b"untouched")
        changed = artifacts[1][1]
        changed.write_bytes(b"replaced")
        registry.close()
        self.assertFalse(artifacts[0][1].exists())
        self.assertEqual(changed.read_bytes(),b"replaced")
        self.assertEqual(private.read_bytes(),b"untouched")

    def test_export_preflight_before_reservation_or_render_for_both_layouts(self):
        from app.songfile_manifest import MAX_BYTES
        self.submit({})
        baseline = self.idle()
        song = baseline["song"]
        entry = self.lib.entries[song]
        # Exactly five stereo WAVs fit. Two trios would exceed the decoded
        # limit even with a very small Opus file.
        entry["frames"] = (MAX_BYTES//5-4096)//8
        opts = dict(keys=[-2,3])
        info = dict(baseline["songs"][0],harmony=True)
        with patch.object(self.lib,"info",return_value=info):
            reply = self.send_export(song,opts,400)
            self.assertIn("减少",reply["error"])
            self.assertIn("2 GiB",reply["error"])
            self.assertIsNone(self.control.exports.folder)
            self.assertIsNone(self.control.job)
            self.assertEqual(len(self.calls),1)
            info["harmony"] = False
            self.send_export(song,opts)
            self.idle()
            info.update(shared=True,keys=opts["keys"],harmony=True)
            entry.update(shared=True,shared_tracks={"-2":{"backing":False},"3":{"backing":True}})
            self.send_export(song,opts)
            last = self.idle()["export"]
            entry["frames"] += 1
            self.send_export(song,dict(opts,codec="flac"),400)
            self.assertEqual(self.control.state()["export"],last)
            self.send_export(song,dict(keys=[3]))
            self.idle()
            self.assertEqual(len(self.calls),4)

    def test_prepare_and_export_validate_name_limits_and_same_origin(self):
        self.submit({},400,name="x.html")
        self.submit({},400,name="../test.wav")
        self.submit({"path":"x"},400)
        self.request("/api/prepare?name=x.wav",body=b"\xff"*4,headers=RAW,code=400)
        self.request("/api/prepare?name=x.wav",body=packed({}),headers={**RAW,"Origin":"null"},code=403)
        self.request("/api/prepare?name=x.wav",body=packed({}),headers={"Content-Type":"text/plain"},code=415)
        self.request("/api/import?name=x.html",body=b"",headers={**RAW,"Content-Length":str(2**31+1)},code=413)
        self.request("/api/prepare?name=x.wav",body=b"",headers={**RAW,"Content-Length":str(2**30)},code=413)
        self.request("/api/song/song-000000000000000000000000/export",body=dict(keys=[0]),code=404)
        self.assertFalse(self.lib.entries)
        song = self.request("/api/import?name=local.wav",body=silent(),headers=RAW)["song"]
        for opts in ({},{"keys":[]},{"keys":[0],"file":"somewhere"},{"keys":[True]},
                     {"keys":[7]},{"keys":[1],"codec":"mp3"}):
            self.send_export(song,opts,400)
        self.request(f"/api/song/{song}/export",body={"keys":[0]},headers={"Origin":"null"},code=403)
        self.assertFalse(self.calls)
        for suffix in ("css","js"):
            filename = "transfer."+suffix
            (self.root/"web"/filename).write_bytes(b"asset")
            self.assertEqual(self.request("/"+filename),b"asset")

    def test_real_prepare_and_codec_round_trip_via_http_without_original_key(self):
        self.batch.prepare = batch.prepare
        self.batch.export = batch.export
        self.control.runner = self.offline_processor
        options = dict(harmony=True,keys=[-2],lyrics=dict(text="界面检查\n第二个标记",
                                                         language="zh",format="txt"))
        initial = self.submit(options)
        song = initial["song"]
        state = self.idle()
        self.assertNotIn("界面检查",str(initial)+str(state))
        self.assertEqual(self.calls,["separation","separation.harmony","melody","lyrics.alignment","pitch"])
        self.assertEqual(state["songs"][0]["keys"],[0,-2])
        rev = state["songs"][0]["lyrics_revision"]
        self.assertTrue(rev)
        self.submit(dict(options,harmony=False,lyrics=dict(text="不覆盖",language="zh",format="txt")))
        repeat = self.idle()
        self.assertEqual(repeat["songs"][0]["lyrics_revision"],rev)
        self.assertTrue(repeat["player"]["has_backing"])
        self.assertEqual(len(self.calls),5)
        token = self.send_export(song,dict(keys=[3,-2]))["job"]["export_id"]
        ready = self.idle()["export"]
        self.assertEqual(ready["id"],token)
        self.assertEqual(self.calls[5:],["pitch"])
        page = self.request(ready["url"])
        self.assertEqual(len(page),ready["bytes"])
        self.assertIn(b'mc-manifest',page)
        self.assertNotIn(str(self.root).encode(),page)
        loaded = self.request("/api/import?name=shared.HTM",body=page,headers=RAW)
        sid = loaded["song"]
        self.assertNotEqual(song,sid)
        item = next(row for row in loaded["songs"] if row["id"]==sid)
        self.assertTrue(item["shared"] and item["ready"] and item["harmony"] and item["melody"])
        self.assertEqual(set(item["keys"]),{3,-2})
        self.assertEqual(loaded["key"],item["keys"][0])
        self.assertEqual(loaded["mode"],"stems")
        self.assertEqual(loaded["player"]["backing"],1)
        self.assertFalse(loaded["player"]["playing"])
        self.assertEqual(self.request(f"/api/song/{sid}/melody")["notes"][0]["midi"],65)
        saved = self.request(f"/api/song/{sid}/lyrics")
        self.assertEqual(len(saved["lines"]),2)
        self.request(f"/api/song/{sid}/lyrics",body=dict(op="adjust",revision=saved["revision"],offset=.01))
        self.request("/api/action",body=dict(action="mix",inst=.8,vocals=.2,backing=.6))
        self.request("/api/action",body=dict(action="seek",seconds=.035))
        for key in (3,-2):
            p = self.request("/api/action",body=dict(action="pitch",semitones=key))
            self.assertEqual((p["key"],p["player"]["position"]),(key,.035))
        for act in ("separate","harmony","melody"):
            self.request("/api/action",body=dict(action=act),code=400)
        self.request("/api/action",body=dict(action="pitch",semitones=0),code=400)
        self.send_export(sid,dict(keys=[0,3]),400)
        duplicate = self.request("/api/import?name=other.html",body=page,headers=RAW)
        self.assertEqual(duplicate["song"],sid)
        self.assertEqual(len(duplicate["songs"]),2)
        self.assertEqual(duplicate["player"]["backing"],.6)
        self.assertEqual(self.request(f"/api/song/{sid}/lyrics")["offset"],.01)
        self.send_export(sid,dict(keys=[-2],codec="flac"))
        again = self.idle()["export"]
        subset = self.request(again["url"])
        last = self.request("/api/import?name=x.html",body=subset,headers=RAW)
        self.assertEqual(last["key"],-2)
        self.assertEqual(len(last["songs"]),3)
        self.assertEqual(len(self.calls),6)
        self.request("/api/import?name=bad.html",body=b"<script>throw 1</script>",headers=RAW,code=400)
        self.assertEqual(self.request("/api/state")["song"],last["song"])
        self.assertEqual(self.request(ready["url"]),page)
        # If a shared file loses its only key it remains listed but must not
        # prevent unrelated valid songs (or a fresh empty player) from loading.
        broken = last["song"]
        (self.lib.folder(broken)/"shared/-2/vocals.wav").write_bytes(b"not a WAV")
        lib = Library(self.root)
        lib.entries = {broken:lib.entries[broken]}
        controller = Controller(lib,OfflinePlayer())
        self.addCleanup(controller.close)
        self.assertIsNone(controller.state()["song"])
        self.assertFalse(controller.state()["songs"][0]["ready"])
