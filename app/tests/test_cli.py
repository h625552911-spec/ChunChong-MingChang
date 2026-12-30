from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest

from app.tests.test_http import launch
from app.tests.test_controller import wait_for_idle
from app.tests.test_library import publish_harmony, publish_pair, silent


class ClientTest(unittest.TestCase):
    def setUp(self):
        launch(self)
        self.prefix = [sys.executable, "-B", "-X", "utf8", "-m", "app", "--port", str(self.port)]

    def cli(self, *args, code=0):
        result = subprocess.run([*self.prefix, *args], capture_output=True, encoding="utf8", timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout) if not code else result.stderr

    def test_cli_state_and_file_import(self):
        self.assertIsNone(self.cli("state")["song"])
        path = self.root / "音频 [2].wav"
        path.write_bytes(silent())
        self.assertEqual(self.cli("import", str(path))["songs"][0]["title"], "音频 [2]")
        self.assertEqual(self.cli("seek", "0.01")["player"]["position"], .01)
        self.assertEqual(self.control.state()["player"]["position"], .01)
        self.assertTrue(self.cli("pitch", "7", code=1))
        self.assertEqual(self.cli("devices")["devices"][0]["id"], "offline")
        self.cli("configure", "offline", "2", "1")
        self.assertTrue(self.cli("play")["player"]["playing"])
        self.assertFalse(self.cli("pause")["player"]["playing"])

    def test_mcp_lines_share_transport_and_reject_extra_capabilities(self):
        def rpc(i, method, **params):
            return json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params))
        messages = [
            rpc(1, "initialize", protocolVersion="2025-06-18", capabilities={}),
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            rpc(2, "tools/list"),
            rpc(3, "tools/call", name="state", arguments={}),
            rpc(4, "tools/call", name="action", arguments={"action":"mix","inst":.3,"vocals":.5}),
            rpc(5, "tools/call", name="action", arguments={"action":"stop"}),
            rpc(6, "tools/call", name="import", arguments={"file":"secret"}),
            rpc(7, "ping"),
        ]
        result = subprocess.run([*self.prefix, "mcp"], input="\n".join(messages)+"\n",
                                capture_output=True, encoding="utf8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(result.stderr)
        lines = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([m["id"] for m in lines], list(range(1,8)))
        from app import __version__
        self.assertEqual(lines[0]["result"]["serverInfo"]["version"], __version__)
        self.assertEqual(lines[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in lines[1]["result"]["tools"]},
                         {"state","devices","action","lyrics","export"})
        action, = (t for t in lines[1]["result"]["tools"] if t["name"] == "action")
        fields = action["inputSchema"]["properties"]
        self.assertIn("harmony", fields["action"]["enum"])
        self.assertEqual(fields["backing"], {"type":"number","minimum":0,"maximum":1})
        self.assertIsNone(json.loads(lines[2]["result"]["content"][0]["text"])["song"])
        self.assertEqual(self.control.state()["player"]["inst"], .3)
        self.assertTrue(lines[4]["result"]["isError"])
        self.assertIn("error", lines[5])

    def test_cli_export_preflight_rejects_oversized_decode_before_any_work(self):
        path = self.root / "导出容量测试.wav"
        path.write_bytes(silent())
        song = self.cli("import",str(path))["song"]
        self.control.library.entries[song]["frames"] = 48_000*20*60
        error = self.cli("export",song,"--keys","-3","0","3",code=1)
        self.assertIn("减少",error)
        self.assertIn("2 GiB",error)
        self.assertIsNone(self.control.worker)
        self.assertIsNone(self.control.exports.folder)

    def test_cli_prepare_export_download_shared_import_and_mcp(self):
        path = self.root / "试听 [A].wav"
        path.write_bytes(silent())
        text_file = self.root / "文字检查.txt"
        text_file.write_bytes("界面测试".encode("gb18030"))
        stages = []

        def fake(cmd):
            stages.append(cmd[5])
            dest = Path(cmd[-1])
            if cmd[5]=="separation":
                publish_pair(dest, source_hash=hashlib.sha256(silent()).hexdigest())
            elif cmd[5]=="separation.harmony":
                publish_harmony(dest)
            elif cmd[5]=="lyrics.alignment":
                doc = json.loads(Path(cmd[9]).read_bytes())
                doc["lines"][0].update(start=0.,end=.1)
                result = dict(lines=doc["lines"],method="acoustic",warning="请核对时间")
                dest.write_bytes(json.dumps(result).encode())
            elif cmd[5:7]==["dsp","pitch"]:
                publish_pair(Path(cmd[8]),int(cmd[-1]),trio=True)
            else:
                raise AssertionError("unexpected task")

        self.control.runner = fake
        self.cli("prepare",str(path),"--keys","0",code=1)
        self.assertFalse(self.control.library.entries)
        first = self.cli("prepare",str(path),"--harmony","--no-melody","--lyrics",str(text_file),
                         "--language","zh","--keys","-2","2")
        self.assertNotIn("界面测试",str(first))
        self.assertIsNone(wait_for_idle(self.control)["job"])
        self.assertEqual(stages,["separation","separation.harmony","lyrics.alignment","dsp","dsp"])
        token = self.cli("export",first["song"],"--keys","-2","0","--codec","flac")["job"]["export_id"]
        attachment = wait_for_idle(self.control)["export"]
        self.assertEqual(attachment["id"],token)
        target = self.root / "演唱文件.html"
        self.cli("download","../state",str(target),code=1)
        self.cli("download","0"*40,str(target),code=1)
        self.assertFalse(target.exists())
        saved = self.cli("download",token,str(target))
        self.assertEqual(target.stat().st_size,saved["bytes"])
        self.assertEqual(saved["bytes"],attachment["bytes"])
        before = hashlib.sha256(target.read_bytes()).digest()
        self.cli("download",token,str(target),code=1)
        self.assertEqual(before,hashlib.sha256(target.read_bytes()).digest())
        self.cli("prepare",str(target),code=1)
        shared = self.cli("import",str(target))
        self.assertEqual(shared["key"],0)
        self.assertNotEqual(shared["song"],first["song"])

        def request(i,**args):
            return json.dumps(dict(id=i,method="tools/call",jsonrpc="2.0",
                            params=dict(name="export",arguments=dict(id=shared["song"],**args))))
        messages = [request(1,keys=[0],path=str(target)),request(2,keys=[4]),request(3,keys=[-2])]
        p = subprocess.run([*self.prefix,"mcp"],input="\n".join(messages)+"\n",check=True,
                           capture_output=True,encoding="utf8",timeout=10)
        result = [json.loads(line)["result"] for line in p.stdout.splitlines()]
        self.assertEqual([r["isError"] for r in result],[True,True,False])
        pending = json.loads(result[-1]["content"][0]["text"])
        done = wait_for_idle(self.control)
        self.assertEqual(done["export"]["id"],pending["job"]["export_id"])
        self.assertEqual(done["export"]["keys"],[-2])
        self.assertFalse(self.control.engine.refreshed)

    def test_harmony_and_three_gains_are_shared_across_cli_and_stdio(self):
        song_path = self.root / "试样.wav"
        song_path.write_bytes(silent())
        song = self.cli("import", str(song_path))["song"]
        folder = self.control.library.folder(song)
        publish_pair(folder)
        self.cli("select", song)
        self.assertTrue(self.cli("mix", "1", ".15", ".3", code=1))
        self.assertEqual(self.cli("mix", "1", ".15")["player"]["backing"], 0)
        tasks = []

        def produce(cmd):
            tasks.append(cmd[5])
            if cmd[5:7] == ["separation.harmony", "--dir"]:
                publish_harmony(Path(cmd[7]))
            elif cmd[5:8] == ["dsp","pitch","--dir"]:
                publish_pair(Path(cmd[8]), int(cmd[-1]), trio=True)
            else:
                raise ValueError("意外任务")

        def mcp(action, *, error=False, **args):
            req = dict(id=1, method="tools/call", jsonrpc="2.0",
                       params=dict(name="action",arguments=dict(action=action, **args)))
            proc = subprocess.run([*self.prefix,"mcp"], input=json.dumps(req)+"\n",
                                  capture_output=True, encoding="utf8", timeout=10, check=True)
            result = json.loads(proc.stdout)["result"]
            self.assertEqual(result["isError"], error)
            if not error:
                return json.loads(result["content"][0]["text"])

        self.control.runner = produce
        self.assertTrue(mcp("harmony")["job"])
        self.assertTrue(wait_for_idle(self.control)["player"]["has_backing"])
        self.assertIsNone(self.cli("harmony")["job"])
        self.assertEqual(self.cli("mix", ".2", ".5", ".65")["player"]["backing"], .65)
        self.assertEqual(mcp("mix", inst=1, vocals=.24)["player"]["backing"], .24)
        self.assertEqual(mcp("mix", inst=1, vocals=.5, backing=.8)["player"]["backing"], .8)
        mcp("harmony", error=True, id=song)
        mcp("mix", error=True, inst=1, vocals=.5, backing=1.1)
        self.assertTrue(self.cli("pitch", "-2")["job"])
        self.assertEqual(wait_for_idle(self.control)["key"], -2)
        self.assertEqual(mcp("pitch", semitones=0)["pitch_engine"], "Signalsmith Stretch")
        self.assertEqual(mcp("pitch", semitones=-2)["player"]["backing"], .8)
        self.assertEqual(self.cli("mix", ".2", ".4")["player"]["backing"], .4)
        self.assertEqual(tasks, ["separation.harmony", "dsp"])
        self.assertFalse(self.control.engine.refreshed)

    def test_local_stop_releases_token_without_ending_other_processes(self):
        from app.__main__ import main
        with redirect_stdout(io.StringIO()):
            code = main(["--port", str(self.port), "stop"], root=self.root)
        self.assertEqual(code, 0)
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())
        token = self.server.token
        self.server.server_close()
        self.assertFalse(token.exists())

    def test_lyrics_local_file_stdin_and_stdio_share_http_document(self):
        source = self.root/"音频 [标记].wav"
        source.write_bytes(silent())
        sid = self.cli("import",str(source))["song"]
        file = self.root/"文字记录 [测试].txt"
        first = "这是一次界面检查。\n请确认当前标记。"
        file.write_bytes(first.encode("gb18030"))
        self.assertEqual(self.cli("lyrics","get",sid)["revision"],"")
        saved = self.cli("lyrics","save",sid,str(file),"--language","zh")
        rev = saved["songs"][0]["lyrics_revision"]
        self.assertNotIn(first.splitlines()[0],str(saved))
        self.assertEqual(self.cli("lyrics","get",sid)["text"],first)
        self.assertTrue(self.cli("lyrics","save",sid,str(file),"--revision","old",code=1))

        def mcp(op,error=False,**params):
            request = dict(id=1,method="tools/call",jsonrpc="2.0",
                           params=dict(name="lyrics",arguments=dict(id=sid,op=op,**params)))
            proc = subprocess.run([*self.prefix,"mcp"],input=json.dumps(request)+"\n",
                                  capture_output=True,encoding="utf8",timeout=10,check=True)
            response = json.loads(proc.stdout)
            self.assertFalse(proc.stderr)
            self.assertEqual(bool("error" in response or response["result"]["isError"]),error)
            if not error:
                return json.loads(response["result"]["content"][0]["text"])

        self.assertEqual(mcp("get")["revision"],rev)
        mcp("get",error=True,path=str(file))
        mcp("save",error=True,text=first,language="zh",format="auto")
        mcp("save",error=True,revision=rev,path=str(file))
        mcp("adjust",revision=rev,offset=.01,starts=[.005,.05])
        adjusted = self.cli("lyrics","get",sid)
        self.assertEqual(adjusted["method"],"manual")
        self.assertEqual(adjusted["offset"],.01)
        self.cli("lyrics","adjust",sid,"--offset","-.01","--starts",".01",".06")
        self.assertEqual(mcp("get")["lines"][1]["start"],.06)
        mcp("adjust",error=True,revision=rev,offset=.01)
        calls = []

        def produce(cmd):
            doc = json.loads(Path(cmd[9]).read_bytes())
            calls.append(doc)
            for i,item in enumerate(doc["lines"]):
                item.update(start=.04*i,end=.04*(i+1))
            result = dict(lines=doc["lines"],method="neural",warning="")
            Path(cmd[-1]).write_bytes(json.dumps(result).encode())

        self.control.runner = produce
        self.assertTrue(self.cli("lyrics","align",sid)["job"])
        self.assertIsNone(wait_for_idle(self.control)["job"])
        self.assertEqual(calls[0]["lines"][1]["text"],first.splitlines()[1])
        self.assertEqual(mcp("get")["method"],"neural")
        second = "Check the second marker."
        proc = subprocess.run([*self.prefix,"lyrics","save",sid,"-","--language","en"],
                              input=second,capture_output=True,encoding="utf8",timeout=10,check=True)
        self.assertNotIn(second,proc.stdout+proc.stderr)
        current = mcp("get")
        self.assertEqual(current["language"],"en")
        self.assertTrue(mcp("align",revision=current["revision"])["job"])
        self.assertIsNone(wait_for_idle(self.control)["job"])
        current = self.cli("lyrics","get",sid)
        self.assertEqual(current["text"],second)
        mcp("save",revision=current["revision"],text=first,language="zh",format="txt")
        self.assertEqual(self.cli("lyrics","get",sid)["text"],first)
        self.assertEqual(len(calls),2)

    def test_cli_and_stdio_share_new_model_and_reuse_only_an_authenticated_pair(self):
        path = self.root / "original.wav"
        path.write_bytes(silent())
        song = self.cli("import", str(path))["song"]
        folder = self.control.library.folder(song)
        publish_pair(folder, model=dict(file="Kim_Vocal_2.onnx"))
        calls = []
        def produce(args):
            calls.append(args)
            self.assertEqual(args[:6], [str(self.root/".venv-r2/Scripts/python.exe"),
                                        "-B","-X","utf8","-m","separation"])
            self.assertEqual(args[6:9], ["--input",str(folder/"source.wav"),"--out"])
            publish_pair(Path(args[-1]), source_hash=hashlib.sha256(silent()).hexdigest())
        self.control.runner = produce
        def separate_stdio():
            req = {"id":1,"method":"tools/call","jsonrpc":"2.0",
                   "params":{"name":"action","arguments":{"action":"separate"}}}
            proc = subprocess.run([*self.prefix, "mcp"], input=json.dumps(req)+"\n",
                                  capture_output=True, encoding="utf8", timeout=10, check=True)
            reply = json.loads(proc.stdout)["result"]
            self.assertFalse(reply["isError"])
            return json.loads(reply["content"][0]["text"])
        self.assertFalse(self.cli("state")["songs"][0]["ready"])
        self.assertIsNotNone(self.cli("separate")["job"])
        self.assertIsNone(wait_for_idle(self.control)["job"])
        self.assertIsNone(separate_stdio()["job"])
        self.assertEqual(len(calls), 1)
        publish_pair(folder, model=dict(id="kim-mel-band-roformer",sha256="0"*64))
        self.assertIsNotNone(separate_stdio()["job"])
        self.assertIsNone(wait_for_idle(self.control)["job"])
        cached = self.cli("separate")
        self.assertIsNone(cached["job"])
        self.assertEqual(cached["separation_model"], "Kim Mel-Band RoFormer")
        self.assertEqual(len(calls), 2)
