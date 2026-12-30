"""Transport and worker contract tests use silence and original non-song annotations."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.tests import test_http
from app.lyric_jobs import run_alignment
from app.tests.test_controller import wait_for_idle
from app.tests.test_library import publish_harmony, publish_pair, silent

TEXT = "请核对第一个标记。\n请核对第二个标记。"
EMPTY = dict(version=1,revision="",format="txt",language="auto",text="",lines=[],
             method="plain",offset=0,warning="")


class AlignmentInputTest(unittest.TestCase):
    def test_retry_preserves_provenance_and_optional_review_without_private_metadata(self):
        workspace = Path(__file__).resolve().parents[2]/"work/r8/app/tests"
        workspace.mkdir(parents=True,exist_ok=True)
        for method,fmt in (("plain","txt"),("source","lrc"),("manual","srt"),
                           ("acoustic","txt"),("neural","vtt")):
            with self.subTest(method=method), tempfile.TemporaryDirectory(dir=workspace) as temp:
                root = Path(temp)
                primary = root/".venv-align/Scripts/python.exe"
                primary.parent.mkdir(parents=True)
                primary.touch()
                rows = [dict(text=text,start=None if method=="plain" else i,
                             end=None if method=="plain" else i+1)
                        for i,text in enumerate(TEXT.splitlines())]
                if method in ("acoustic","neural","manual"):
                    rows[0]["review"] = False
                    rows[1]["review"] = True
                doc = dict(EMPTY,method=method,format=fmt,offset=.2,revision="private",
                           warning="private",lines=[dict(line, private="omit") for line in rows])
                calls = []

                def run(cmd):
                    path = Path(cmd[9])
                    calls.append(path)
                    payload = json.loads(path.read_bytes())
                    self.assertEqual(payload,dict(lines=rows,method=method,format=fmt,
                                                  duration=2.,language="auto"))
                    if len(calls)==1:
                        raise RuntimeError("simulate fallback")
                    output = dict(lines=rows,method="acoustic",warning="test")
                    Path(cmd[-1]).write_bytes(json.dumps(output).encode())

                run_alignment(root,root/"test.wav",doc,2.,run)
                self.assertEqual(len(calls),2)
                self.assertFalse(any(path.exists() for path in calls))


class LyricsTest(unittest.TestCase):
    request = test_http.HttpTest.request

    def setUp(self):
        test_http.launch(self)
        self.song = self.upload(silent())["song"]
        self.url = f"/api/song/{self.song}/lyrics"
        self.folder = self.control.library.folder(self.song)
        self.file = self.folder/"lyrics.json"
        self.temp = self.root/"work/r6/app"
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.addCleanup(self.release.set)
        self.commands = []
        self.control.runner = self.align

    def upload(self, data):
        return self.request("/api/import?name=test.wav",body=data,
                            headers={"Content-Type":"application/octet-stream"})

    def post(self, op="save", revision="", code=200, **kwargs):
        values = dict(text=TEXT,format="auto",language="zh") if op!="adjust" else {}
        values.update(kwargs)
        return self.request(self.url,body=dict(op=op,revision=revision,**values),code=code)

    def align(self, cmd):
        self.commands.append(cmd)
        self.started.set()
        self.assertTrue(self.release.wait(4))
        self.assertEqual(cmd[1:7],["-B","-X","utf8","-m","lyrics.alignment","--audio"])
        self.assertEqual(cmd[8::2],["--input","--output"])
        self.assertTrue(Path(cmd[7]).is_absolute())
        self.assertTrue(Path(cmd[9]).is_relative_to(self.temp))
        self.assertEqual(Path(cmd[9]).parent,Path(cmd[11]).parent)
        self.assertNotIn(TEXT.splitlines()[0],str(cmd))
        doc = json.loads(Path(cmd[9]).read_bytes())
        self.assertEqual(set(doc),{"lines","duration","language","method","format"})
        lines = [dict(text=v["text"],start=i*.04,end=(i+1)*.04,review=i==1)
                 for i,v in enumerate(doc["lines"])]
        result = dict(lines=lines,method="acoustic",warning="仅按人声段落估时，请人工校正。")
        Path(cmd[11]).write_text(json.dumps(result),encoding="utf8")

    def finish(self):
        state = wait_for_idle(self.control)
        self.assertIsNone(state["job"],state["job"])
        self.assertNotIn(TEXT.splitlines()[0],str(state))
        self.assertFalse(self.control.engine.refreshed)
        return state

    def test_empty_save_adjust_revision_and_private_state(self):
        self.assertEqual(self.request(self.url),EMPTY)
        self.assertFalse(self.file.exists())
        self.assertEqual(self.request("/api/state")["songs"][0]["lyrics_revision"],"")
        state = self.post()
        rev = state["songs"][0]["lyrics_revision"]
        self.assertTrue(rev and state["songs"][0]["lyrics"])
        self.assertNotIn(TEXT.splitlines()[0],str(state))
        saved = self.request(self.url)
        self.assertEqual(saved["revision"],rev)
        self.assertEqual(saved["text"],TEXT)
        self.assertEqual([line["start"] for line in saved["lines"]],[None,None])
        self.assertTrue(self.file.exists())
        self.post(revision="",code=409)
        self.post("adjust",rev,400,offset=.01,starts=[.05,.02])
        self.post("adjust",rev,400,offset=.01,starts=[.02])
        self.post("adjust",rev,offset=.01,starts=[0,.05])
        adjusted = self.request(self.url)
        self.assertNotEqual(adjusted["revision"],rev)
        self.assertEqual(adjusted["offset"],.01)
        self.assertEqual(adjusted["method"],"manual")
        self.post("adjust",adjusted["revision"],offset=-.01)
        updated = self.request(self.url)
        self.assertEqual(updated["lines"],adjusted["lines"])
        self.assertEqual(updated["offset"],-.01)
        self.assertEqual(updated["text"],TEXT)

    def test_only_same_origin_bounded_json_and_registered_song_ids(self):
        for headers in [{"Origin":"null"},{"Origin":"https://outside.test"},
                        {"Host":"localhost:17861"},{"Sec-Fetch-Site":"cross-site"}]:
            self.request(self.url,headers=headers,code=403)
            self.request(self.url,body={},headers=headers,code=403)
        for name in ["..","%2e%2e","song-000000000000000000000000","not-registered",self.song+"/.."]:
            path = f"/api/song/{name}/lyrics"
            self.request(path,code=404)
            self.request(path,body={},code=404)
        self.request(self.url+"?other=true",body={},code=404)
        self.request(self.url,body=b"{}",headers={"Content-Type":"text/plain"},code=415)
        self.request(self.url,body=b"{}",headers={"Content-Type":"application/json",
                                                  "Content-Length":str(16*1024**2)},code=413)
        for data in [[],{},{"op":"save","text":TEXT,"language":"zh","format":"txt"},
                     {"op":"align","revision":"","language":"zh","format":"txt","text":TEXT,
                      "audio":"outside.wav"}]:
            self.request(self.url,body=data,code=400)
        for name,mime in [("lyrics.js","test-js"),("lyrics.css","test-css")]:
            (self.root/"web"/name).write_text(mime,encoding="utf8")
            self.assertEqual(self.request("/"+name),mime.encode())
        self.request("/lyrics.json",code=404)
        self.assertFalse(self.file.exists())
        self.assertFalse(self.commands)

    def test_timed_sources_keep_original_times_on_save_and_can_be_realigned(self):
        # Synthetic annotations only. A successful constrained model can improve
        # the times even if every line already has a complete timestamp.
        first, second = TEXT.splitlines()
        sources = {
            "lrc":f"[00:00.010]{first}\n[00:00.060]{second}",
            "srt":(f"1\n00:00:00,010 --> 00:00:00,050\n{first}\n\n"
                   f"2\n00:00:00,060 --> 00:00:00,090\n{second}"),
            "vtt":(f"WEBVTT\n\n00:00.010 --> 00:00.050\n{first}\n\n"
                   f"00:00.060 --> 00:00.090\n{second}"),
        }
        inputs = []

        def model(cmd):
            inputs.append(json.loads(Path(cmd[9]).read_bytes()))
            self.align(cmd)
            out = Path(cmd[-1])
            result = json.loads(out.read_bytes())
            result.update(method="neural",warning="")
            out.write_bytes(json.dumps(result).encode())

        self.control.runner = model
        revision = ""
        for fmt,source in sources.items():
            with self.subTest(fmt=fmt):
                previous = len(inputs)
                self.post("save",revision,text=source)
                self.assertEqual(len(inputs),previous)
                saved = self.request(self.url)
                self.assertEqual(saved["method"],"source")
                self.assertEqual(saved["format"],fmt)
                self.assertEqual([line["start"] for line in saved["lines"]],[.01,.06])
                self.post("align",saved["revision"],text=source)
                self.finish()
                self.assertEqual(inputs[-1]["lines"],saved["lines"])
                self.assertEqual((inputs[-1]["method"],inputs[-1]["format"]),("source",fmt))
                updated = self.request(self.url)
                self.assertEqual(updated["text"],source)
                self.assertEqual(updated["method"],"neural")
                self.assertEqual([line["start"] for line in updated["lines"]],[0,.04])
                revision = updated["revision"]

    def test_alignment_reuses_existing_times_without_changing_offset(self):
        self.post("save")
        original = self.request(self.url)
        self.post("adjust",original["revision"],offset=.01,starts=[.01,.06])
        saved = self.request(self.url)

        def preserve(cmd):
            source = json.loads(Path(cmd[9]).read_bytes())
            self.assertEqual(source["lines"],saved["lines"])
            self.assertEqual((source["method"],source["format"]),("manual","txt"))
            result = dict(method="acoustic",lines=source["lines"],warning="原时标已保留。")
            Path(cmd[-1]).write_bytes(json.dumps(result).encode())

        self.control.runner = preserve
        self.post("align",saved["revision"])
        state = self.finish()
        current = self.request(self.url)
        self.assertEqual(current["offset"],.01)
        self.assertEqual(current["lines"],saved["lines"])
        self.assertIn("保留",state["message"])
        self.assertNotIn(TEXT.splitlines()[0],str(state))

    def test_read_error_does_not_block_transport_or_expose_other_assets(self):
        self.file.write_bytes(b"invalid")
        self.request(self.url,code=400)
        state = self.request("/api/action",body=dict(action="seek",seconds=.03))
        self.assertEqual(state["player"]["position"],.03)
        self.assertFalse(state["songs"][0]["lyrics"])
        self.assertEqual(state["songs"][0]["lyrics_revision"],"")
        self.post("save",code=400)
        self.assertEqual(self.file.read_bytes(),b"invalid")
        self.request(self.url+".json",code=404)
        self.request(self.url+"/../.lyrics-history/private.json",code=404)

    def test_duplicate_alignment_while_audio_job_owns_slot_is_rejected(self):
        publish_pair(self.folder)
        self.control.action(dict(action="select",id=self.song))

        def worker(cmd):
            self.started.set()
            self.assertTrue(self.release.wait(4))
            publish_harmony(Path(cmd[-1]))

        self.control.runner = worker
        self.release.clear()
        self.request("/api/action",body=dict(action="harmony"))
        self.assertTrue(self.started.wait(2))
        self.post("align",code=409)
        self.release.set()
        self.finish()
        self.assertFalse(self.file.exists())

    def test_prompt_alignment_original_pair_and_harmony_at_nonzero_key(self):
        revision = ""
        inputs = []

        def capture(cmd):
            inputs.append(json.loads(Path(cmd[9]).read_bytes()))
            self.align(cmd)

        self.control.runner = capture
        for stage,filename in enumerate(("original.wav","vocals.wav","harmony/lead.wav")):
            if stage==1:
                publish_pair(self.folder)
            elif stage==2:
                publish_harmony(self.folder)
                publish_pair(self.folder,-3,trio=True)
                self.control.action(dict(action="pitch",semitones=-3))
            self.control.action(dict(action="seek",seconds=.05))
            queued = self.post("align",revision)
            self.assertEqual(queued["job"]["song"],self.song)
            self.assertIn("歌词",queued["job"]["task"])
            after = self.finish()
            self.assertEqual(inputs[-1]["format"],"txt")
            self.assertEqual(inputs[-1]["method"],"acoustic" if stage else "plain")
            if stage:
                self.assertEqual([row["review"] for row in inputs[-1]["lines"]],[False,True])
            else:
                self.assertTrue(all("review" not in row for row in inputs[-1]["lines"]))
            self.assertEqual(after["player"]["position"],.05)
            self.assertEqual(after["key"],-3 if stage==2 else 0)
            self.assertEqual(Path(self.commands[-1][7]),self.folder/filename)
            self.assertEqual(Path(self.commands[-1][0]),self.root/".venv-dsp/Scripts/python.exe")
            self.assertFalse(Path(self.commands[-1][9]).parent.exists())
            doc = self.request(self.url)
            self.assertEqual(doc["method"],"acoustic")
            self.assertEqual(doc["text"],TEXT)
            self.assertTrue(doc["lines"][1]["review"])
            self.assertNotEqual(doc["revision"],revision)
            revision = doc["revision"]

    def test_alignment_is_exclusive_and_switch_does_not_change_target(self):
        self.post()
        old = self.request(self.url)
        self.release.clear()
        self.post("align",old["revision"])
        self.assertTrue(self.started.wait(2))
        self.assertEqual(self.request(self.url),old)
        self.post("adjust",old["revision"],409,offset=.01)
        self.post("save",old["revision"],409)
        self.post("align",old["revision"],409)
        self.request("/api/action",body=dict(action="separate"),code=409)
        other = self.upload(silent(3600))["song"]
        other_url = f"/api/song/{other}/lyrics"
        self.request(other_url,body=dict(op="align",revision="",format="auto",language="zh",
                                         text=TEXT),code=409)
        state = self.request(other_url,body=dict(op="save",revision="",format="txt",language="zh",
                                                  text="已选中另一条测试记录。"))
        self.release.set()
        after = self.finish()
        self.assertEqual(after["song"],other)
        self.assertEqual(after["message"],state["message"])
        self.assertEqual(self.request(other_url)["method"],"plain")
        self.assertEqual(self.request(self.url)["method"],"acoustic")

    def test_reject_changed_text_bad_output_private_errors_and_retry(self):
        self.post()
        old = self.request(self.url)
        contents = self.file.read_bytes()

        def changed(cmd):
            self.align(cmd)
            out = Path(cmd[-1])
            item = json.loads(out.read_bytes())
            item["lines"][0]["text"] = "应当拒绝替换文本。"
            out.write_text(json.dumps(item),encoding="utf8")

        def failed(_):
            raise RuntimeError(TEXT)

        for worker in (changed,failed):
            self.control.runner = worker
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.post("align",old["revision"])
                after = wait_for_idle(self.control)
            self.assertTrue(after["job"]["error"])
            self.assertNotIn(TEXT.splitlines()[0],str(after)+errors.getvalue())
            self.assertEqual(self.file.read_bytes(),contents)
        self.control.runner = self.align
        self.post("align",old["revision"])
        self.finish()

    def test_revision_and_audio_changes_while_aligning_do_not_publish(self):
        self.post()
        old = self.request(self.url)
        self.release.clear()
        self.post("align",old["revision"])
        self.assertTrue(self.started.wait(2))
        changed = old.copy()
        changed["revision"] = "e"*32
        self.file.write_bytes(json.dumps(changed).encode())
        before = self.file.read_bytes()
        self.release.set()
        self.assertTrue(wait_for_idle(self.control)["job"]["error"])
        self.assertEqual(self.file.read_bytes(),before)
        self.file.write_bytes(json.dumps(old).encode())
        self.started.clear()
        self.release.clear()
        self.post("align",old["revision"])
        self.assertTrue(self.started.wait(2))
        (self.folder/"original.wav").write_bytes(silent(2400))
        self.release.set()
        self.assertTrue(wait_for_idle(self.control)["job"]["error"])
        self.assertEqual(self.request(self.url)["revision"],old["revision"])

    def test_missing_neural_runtime_can_fall_back_without_logging(self):
        interpreter = self.root/".venv-align/Scripts/python.exe"
        interpreter.parent.mkdir(parents=True)
        interpreter.touch()
        attempts = []

        def fake_run(cmd,**options):
            self.assertIs(options["stdout"],subprocess.DEVNULL)
            self.assertIs(options["stderr"],subprocess.DEVNULL)
            attempts.append(cmd[0])
            if len(attempts)==1:
                raise OSError("unavailable")
            self.align(cmd)
            return subprocess.CompletedProcess(cmd,0)

        self.control.runner = self.control._run_process
        with patch("app.controller.subprocess.run",side_effect=fake_run):
            self.post("align")
            self.finish()
        self.assertEqual(attempts,[str(interpreter),str(self.root/".venv-dsp/Scripts/python.exe")])
        self.assertFalse(list(self.root.rglob("processor.log")))
        self.assertTrue(self.request(self.url)["warning"])
