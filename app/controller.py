"""One serialized transport per server, one offline processor at a time."""
import json
import math
import os
import subprocess
import threading

from . import batch, lyrics_store, routes
from .audio import RATE
from .library import MODEL, PITCH_ENGINE, Library, child, upload_suffix, write_json
from .lyric_jobs import AlignmentFailure, run_alignment
from .transfer import Exports, check_export_size

FIELDS = {
    "select": {"id"}, "play": set(), "pause": set(), "seek": {"seconds"},
    "mix": {"inst", "vocals"},
    "configure": {"output_id", "left", "right", "input_id", "input_channel"},
    "pitch": {"semitones"}, "separate": set(), "harmony": set(), "melody": set(),
}
TASKS = {"separate": f"正在用 {MODEL['name']} 分离人声和伴奏",
         "melody": "正在分析主唱旋律", "pitch": f"正在用 {PITCH_ENGINE} 变调",
         "harmony": "正在从 Kim 人声中分离主唱和和声"}
ALIGN_TASK = "正在根据原唱对齐歌词"


class Busy(RuntimeError):
    pass


def _gain(n):
    return type(n) in (float, int) and 0 <= n <= 1


def _channel(n):
    return type(n) == int and 1 <= n <= 65535


def _device(value):
    return isinstance(value, str) and 0 < len(value) <= 512 and value.isprintable()


def validate(data):
    if not isinstance(data, dict) or not isinstance(data.get("action"), str):
        raise ValueError("请提交包含 action 的 JSON 对象")
    name = data["action"]
    args = {k: v for k, v in data.items() if k != "action"}
    if name == "configure":
        args.setdefault("input_id", None)
        args.setdefault("input_channel", None)
    required = set(args) - {"backing"} if name == "mix" else set(args)
    if name not in FIELDS or required != FIELDS[name]:
        raise ValueError("操作或参数名称不正确")
    if name == "configure":
        if (not _device(args["output_id"]) or not _channel(args["left"])
                or not _channel(args["right"]) or args["left"] == args["right"]):
            raise ValueError("请选择输出设备和不同的左右通道，编号从 1 开始")
        if not ((args["input_id"] is None and args["input_channel"] is None)
                or (_device(args["input_id"]) and _channel(args["input_channel"]))):
            raise ValueError("输入设备和通道须同时选择或同时关闭")
    if name == "mix" and not all(_gain(g) for g in args.values()):
        raise ValueError("伴奏、人声和和声增益须在 0 到 1 之间")
    if name == "seek":
        seconds = args["seconds"]
        if type(seconds) not in (int, float) or not 0 <= seconds < math.inf:
            raise ValueError("播放位置须为非负有限秒数")
    if name == "pitch":
        key = args["semitones"]
        if type(key) != int or not -6 <= key <= 6:
            raise ValueError("半音数须为 -6 到 6 的整数")
    return name, args


class Controller:
    def __init__(self, library: Library, engine, runner=None):
        self.library, self.engine = library, engine
        self.runner = runner or self._run_process
        self.lock = threading.RLock()
        self.import_lock = threading.Lock()
        self.song, self.key, self.mode = None, 0, "original"
        self.revision = 0
        self.job, self.worker, self.message = None, None, ""
        self.preparing_upload = False
        self.transfer_song = None
        self.exports = Exports(library.root)
        self.closing = False
        self.last_devices = None
        self.settings_path = child(library.base, "settings.json")
        self.settings = {}
        if self.settings_path.is_file():
            self.settings = json.loads(self.settings_path.read_text(encoding="utf8"))
        for song in sorted(library.entries):
            if library.entries[song].get("shared") and not library.info(song)["keys"]:
                continue
            self._load(song)
            break
        else:
            self.engine.mix(1, 0)

    def _saved_mix(self, song, triple):
        # Treat the previous global mix as the initial value only. Never use
        # another song's live faders when loading a new song or layout.
        legacy = self.settings.get("mix", {"inst": 1, "vocals": 0})
        saved = self.settings.get("mix_by_song", {}).get(song, {})
        pair = saved.get("pair", legacy)
        value = saved.get("trio", pair) if triple else pair
        gains = dict(inst=value["inst"], vocals=value["vocals"])
        if triple:
            gains["backing"] = value.get("backing", value["vocals"])
        return gains

    def _mix(self, gains):
        player = self.engine.status()
        triple = player["has_backing"]
        if triple:
            gains.setdefault("backing", gains["vocals"])
        elif gains.pop("backing", 0) != 0:
            raise ValueError("尚未载入和声，和声增益须省略或设为 0")
        self.engine.mix(**gains)
        if self.mode == "stems":
            by_song = dict(self.settings.get("mix_by_song", {}))
            saved = dict(by_song.get(self.song, {}))
            saved["trio" if triple else "pair"] = gains
            by_song[self.song] = saved
            updated = dict(self.settings, mix_by_song=by_song)
            try:
                write_json(self.settings_path, updated)
            except Exception:
                self.engine.mix(player["inst"], player["vocals"], player["backing"])
                raise
            self.settings = updated

    def _initial_mix(self, song):
        by_song = dict(self.settings.get("mix_by_song", {}))
        if song in by_song:
            return
        by_song[song] = {"pair": dict(inst=1,vocals=0),
                         "trio": dict(inst=1,vocals=0,backing=1)}
        updated = dict(self.settings,mix_by_song=by_song)
        write_json(self.settings_path, updated)
        self.settings = updated

    def _load(self, song, key=None, preserve=False):
        info = self.library.info(song)
        shared = info.get("shared",False)
        if key is None:
            if shared and not info["keys"]:
                raise ValueError("演唱文件没有可用调号")
            key = info["keys"][0] if shared and 0 not in info["keys"] else 0
        if (key or shared) and key not in info["keys"]:
            raise ValueError("该调音轨尚未就绪")
        position = self.engine.status()["position"] if preserve else 0
        if info["ready"] or shared:
            paths, gain = self.library.playback(song, key)
            extra = {"gain": gain} if shared or (len(paths) == 3 and key == 0) else {}
            self.engine.load(*map(str, paths), **extra)
            self.engine.mix(**self._saved_mix(song, len(paths) == 3))
            mode = "stems"
        else:
            original = child(self.library.folder(song), "original.wav")
            self.engine.load(str(original))
            # Single-file playback only uses the first channel pair. Its gain
            # must remain independent of a muted accompaniment / solo vocal.
            self.engine.mix(1, 0)
            mode = "original"
        self.song, self.mode, self.key = song, mode, key
        self.revision += 1
        if position:
            self.engine.seek(position)

    def state(self):
        with self.lock:
            return dict(songs=self.library.songs(), song=self.song, key=self.key, mode=self.mode,
                        player=self.engine.status(), job=self.job, message=self.message,
                        export=self.exports.latest,
                        saved_route=routes.describe(self.settings),
                        separation_model=MODEL["name"], pitch_engine=PITCH_ENGINE)

    def devices(self):
        with self.lock:
            self.last_devices = None
            self.last_devices = self.engine.devices()
            return {"warning": "", **self.last_devices, "saved_route": routes.describe(self.settings)}

    def _route(self, args=None):
        updated = dict(self.settings)
        if args is None:
            self.last_devices = None
            routes.restore(self.engine, updated)
        else:
            routes.configure(self.engine, updated, args, self.last_devices)
        if updated != self.settings:
            try:
                write_json(self.settings_path, updated)
            except OSError as exc:
                raise RuntimeError("已应用设备，但未能保存通道设置，请检查曲库权限并重新应用。") from exc
            self.settings = updated

    def ingest(self, name, stream, length):
        return self._upload(name, stream, length, prepare=False)

    def prepare(self, name, stream, length):
        return self._upload(name, stream, length, prepare=True)

    def _idle(self):
        if self.closing:
            raise Busy("服务正在关闭")
        if self.preparing_upload or (self.job and not self.job["error"]):
            raise Busy("已有后台任务，请等待完成")

    def _upload(self, name, stream, length, *, prepare):
        if not self.import_lock.acquire(blocking=False):
            raise Busy("已有文件正在入库，请稍后重试")
        try:
            with self.lock:
                if self.closing:
                    raise Busy("服务正在关闭")
                if prepare:
                    self._idle()
                    self.preparing_upload = True
                previous = set(self.library.entries)
                selection = self.revision
            # Reserve the worker before reading a potentially slow request. Do
            # not hold the transport lock across the upload, decoding or import.
            if prepare:
                upload_suffix(name)  # Audio only. Reject HTML before reading or staging any bytes.
                options,length = batch.parse_upload(stream,length)
            song = self.library.ingest(name, stream, length)
            with self.lock:
                if self.closing:
                    raise Busy("服务正在关闭")
                shared = self.library.info(song).get("shared",False)
                if shared and prepare:
                    raise ValueError("演唱文件不能重新分离")
                if song not in previous and (shared or prepare):
                    self._initial_mix(song)
                if selection == self.revision:
                    self._load(song,preserve=prepare and self.song==song)
                    self.message = "已载入演唱文件" if shared else "已载入歌曲"
                if prepare:
                    self._start_job(song,"正在准备歌曲",self._finish_transfer,options,None)
                    self.transfer_song = song
                return self.state()
        finally:
            if prepare:
                with self.lock:
                    self.preparing_upload = False
            self.import_lock.release()

    def export(self, song, data):
        with self.lock:
            self._idle()
            options = batch.validate_export(data)
            info = self.library.info(song)
            if info.get("shared") and not set(options["keys"]).issubset(info["keys"]):
                raise ValueError("演唱文件只能导出已有的调号")
            check_export_size(self.library.entries[song], info, options["keys"])
            ticket = self.exports.reserve()
            self._start_job(song,"正在准备导出演唱文件",self._finish_transfer,options,ticket)
            self.transfer_song = song
            self.job["export_id"] = ticket[0]
            return self.state()

    def download(self, token):
        with self.lock:
            return self.exports.open(token)

    def _finish_transfer(self, song, revision, options, ticket):
        def progress(task):
            with self.lock:
                self.job = {**self.job, "task":task}

        error = ""
        message = ""
        try:
            if ticket is None:
                message = batch.prepare(self,song,options,progress)
            else:
                token,target = ticket
                filename = batch.export(self,song,options,target,progress)
                message = "演唱文件已生成，可下载"
        except batch.BatchError as exc:
            error = str(exc) or "处理未完成，请重试"
        except Exception:
            # Unexpected exceptions can include paths, lyric text or tool output.
            error = ("导出未完成，请检查调号、文件大小和可用磁盘空间" if ticket else
                     "歌曲准备未完成，已保留可用成果，请检查本机处理环境并重试")
        with self.lock:
            # Expose the new attachment and finish its matching job in the
            # same state transition. Never replace a prior success on error.
            if ticket:
                if not error:
                    try:
                        self.exports.publish(token,song,options["keys"],filename)
                    except Exception:
                        error = "导出文件未通过检查或写入失败，请减少调号或检查磁盘空间"
                if error:
                    self.exports.discard(ticket[0])
            current = self.song == song and self.revision == revision and not self.closing
            if current and ticket is None:
                try:
                    if self.library.info(song)["ready"]:
                        self._load(song,preserve=True)
                except Exception:
                    error = error or "处理已结束，但音轨加载失败，请重新选择歌曲"
            if current and not error:
                self.message = message
            self.transfer_song = None
            self.job = {**self.job,"error":error} if error else None

    def lyrics(self, song):
        with self.lock:
            return lyrics_store.load(self.library.folder(song), self.library.entries[song])

    def edit_lyrics(self, song, data):
        with self.lock:
            if self.closing:
                raise Busy("服务正在关闭")
            if not isinstance(data, dict) or not isinstance(data.get("revision"), str):
                raise ValueError("歌词请求必须提供当前版本 revision")
            op = data.get("op")
            if op in ("save", "align"):
                allowed = {"op", "revision", "text", "language", "format"}
            elif op == "adjust":
                allowed = {"op", "revision", "offset", "starts"}
            else:
                raise ValueError("歌词操作无效")
            if data.keys() - allowed:
                raise ValueError("歌词请求含有不支持的参数")
            if self.transfer_song == song:
                raise Busy("本曲正在准备或导出，请完成后再修改歌词")
            if op == "align" and self.preparing_upload:
                raise Busy("歌曲正在入库，请稍后重试")
            if self.job and not self.job["error"]:
                if self.job["task"] == ALIGN_TASK and self.job["song"] == song:
                    raise Busy("本曲正在对齐歌词，请在完成后再修改")
                if op == "align":
                    raise Busy("已有后台任务，请等待完成")
            folder, entry = self.library.folder(song), self.library.entries[song]
            try:
                document = lyrics_store.prepare(folder, entry, data)
                if op == "align":
                    snapshot = self.library.alignment_source(song)
                    self._start_job(song, ALIGN_TASK, self._finish_lyrics, document, snapshot)
                else:
                    lyrics_store.commit(folder, entry, document)
                    if self.job and self.job["task"] == ALIGN_TASK and self.job["song"] == song:
                        self.job = None
                    if song == self.song:
                        self.message = "已保存歌词时间" if op == "adjust" else "已保存歌词"
            except lyrics_store.Conflict as exc:
                raise Busy("歌词版本已变化，请重新读取后再修改") from exc
            return self.state()

    def _finish_lyrics(self, song, revision, document, snapshot):
        error = ""
        try:
            duration = self.library.entries[song]["frames"] / RATE
            result = run_alignment(self.library.root, snapshot[0], document, duration, self.runner)
            with self.lock:
                if self.library.alignment_source(song) != snapshot:
                    raise AlignmentFailure("对齐期间原调音轨发生变化，请重新对齐。")
                pending = lyrics_store.aligned(document, result, duration)
                lyrics_store.commit(self.library.folder(song), self.library.entries[song], pending)
        except lyrics_store.Conflict:
            error = "歌词已更新，本次对齐未覆盖新版本，请重新读取。"
        except AlignmentFailure as exc:
            error = str(exc)
        except Exception:
            # Parser/worker errors can include the user's text. Never copy them to state or logs.
            error = "歌词对齐或校验失败，原有记录已保留。请核对原文、原调音轨和本机环境后重试。"
        with self.lock:
            current = revision == self.revision and not self.closing
            if current and not error and song == self.song:
                if pending["method"] == "neural":
                    self.message = "歌词已按原唱对齐，请核对时间"
                elif all(a["start"] == b["start"] and a["end"] == b["end"]
                         for a,b in zip(document["lines"],pending["lines"])):
                    self.message = "未获得更可靠的匹配，已保留原有歌词时间，请人工核对"
                else:
                    self.message = "歌词已按人声段落估时，请核对时间"
            self.job = {**self.job, "error": error} if current and error else None

    def action(self, data):
        name, args = validate(data)
        with self.lock:
            if self.closing:
                raise Busy("服务正在关闭")
            if name == "mix":
                self._mix(args)
            elif name == "configure":
                self._route(args)
            elif name == "select":
                self._load(args["id"])
                self.message = ""
                if self.job and self.job["error"]:
                    self.job = None
            elif name == "pause":
                self.engine.pause()
            elif not self.song:
                raise ValueError("请先导入或选择一首歌曲")
            elif name == "play":
                if (self.mode == "original" and self.transfer_song != self.song
                        and self.library.aligned(self.song, 0)):
                    self._load(self.song, preserve=True)
                if (self.engine.status()["output_id"] is None
                        and self.settings.get("configure") is not None):
                    self._route()
                self.engine.play()
            elif name == "seek":
                self.engine.seek(min(args["seconds"], self.engine.status()["duration"]))
            else:
                self._process(name, args.get("semitones", 0))
            return self.state()

    def _process(self, name, key):
        self._idle()
        info = self.library.info(self.song)
        if info.get("shared"):
            if name != "pitch":
                raise ValueError("演唱文件不能重新分轨、提取和声或分析旋律")
            if key not in info["keys"]:
                raise ValueError("演唱文件未包含该调号")
        elif name != "separate" and not info["ready"]:
            raise ValueError("请先分离人声与伴奏")
        self.job = None
        if name == "pitch" and key in info["keys"]:
            if (self.mode != "stems" or self.key != key or
                    (not info.get("shared") and self.engine.status()["has_backing"] != info["harmony"])):
                self._load(self.song, key, preserve=True)
            self.message = "已切换到原调" if not key else f"已切换至 {key:+d} 半音"
            return
        if name == "separate" and info["ready"]:
            if self.mode == "original":
                self._load(self.song, preserve=True)
            self.message = "Kim 人声和伴奏已就绪"
            return
        if name == "harmony" and info["harmony"]:
            if not self.engine.status()["has_backing"]:
                was_shifted = bool(self.key)
                self._load(self.song, preserve=True)
                self.message = self._harmony_message(was_shifted)
            else:
                self.message = "主唱与和声已就绪"
            return
        if name == "melody" and info["melody"]:
            self.message = "旋律已就绪"
            return

        root = self.library.root
        if name == "separate":
            source = self.library.source(self.song)
            if not source.is_file():
                raise ValueError("找不到登记的音频原件")
            cmd = [str(root / ".venv-r2/Scripts/python.exe"), "-B", "-X", "utf8",
                   "-m", "separation", "--input", str(source)]
        elif name == "harmony":
            cmd = [str(root / ".venv-r2/Scripts/python.exe"), "-B", "-X", "utf8",
                   "-m", "separation.harmony", "--dir"]
        else:
            cmd = [str(root / ".venv-dsp/Scripts/python.exe"), "-B", "-X", "utf8",
                   "-m", "dsp", name, "--dir"]
        task = TASKS[name] + (f"（{key:+d} 半音）" if key else "")
        self._start_job(self.song, task, self._finish, name, key, cmd)

    def _start_job(self, song, task, finish, *args):
        self.job = dict(task=task, song=song, error="")
        if song == self.song:
            self.message = ""
        self.worker = threading.Thread(target=finish,
            args=(song, self.revision, *args), daemon=False, name="offline-processor")
        try:
            self.worker.start()
        except RuntimeError:
            self.worker = self.job = None
            raise

    def _run_process(self, cmd):
        if cmd[5] == "lyrics.alignment":
            result = subprocess.run(cmd, cwd=self.library.root, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env={**os.environ, "PYTHONUTF8":"1", "HF_HUB_OFFLINE":"1", "TRANSFORMERS_OFFLINE":"1"})
            if result.returncode:
                raise RuntimeError("本机对齐进程未能完成")
            return
        log = self.library.root / "work/r5/app/processor.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("wb") as f:
            try:
                result = subprocess.run(cmd, cwd=self.library.root, stdin=subprocess.DEVNULL,
                    stdout=f, stderr=f, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env={**os.environ, "PYTHONUTF8": "1"})
            except OSError as exc:
                raise RuntimeError("无法启动处理程序，请检查分离和 DSP 环境") from exc
        if result.returncode:
            raise RuntimeError(f"音频处理失败（退出码 {result.returncode}），详情见 work/r5/app/processor.log")

    @staticmethod
    def _harmony_message(was_shifted):
        return ("主唱与和声已分离，已暂停并回到原调，保留播放位置。请重新选择调号。"
                if was_shifted else "主唱与和声已分离，已载入三轨")

    def _finish(self, song, revision, name, key, cmd):
        try:
            if name == "separate":
                self.library.separate(song, lambda tmp: self.runner([*cmd, "--out", str(tmp)]))
            elif name == "melody":
                self.library.analyse(song, lambda tmp: self.runner([*cmd, str(tmp)]))
            elif name == "harmony":
                self.library.derive(song, None, lambda tmp: self.runner([*cmd, str(tmp)]))
            else:
                self.library.derive(song, key, lambda tmp: self.runner([*cmd, str(tmp),
                                                                          "--semitones", str(key)]))
            info = self.library.info(song)
            valid = info[name] if name in {"melody", "harmony"} else key in info["keys"]
            if not valid:
                raise ValueError("处理结果缺失或校验未通过")
            with self.lock:
                current = self.revision == revision and not self.closing
                was_shifted = bool(self.key)
                if current and name != "melody":
                    self._load(song, key, preserve=True)
                if current:
                    self.message = {"pitch": f"{key:+d} 半音已就绪", "melody": "旋律已就绪",
                                    "harmony": self._harmony_message(was_shifted),
                                    "separate": "人声和伴奏已就绪"}[name]
                self.job = None
        except Exception as exc:
            error = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else "后台处理失败，请检查本地环境"
            with self.lock:
                self.job = ({**self.job, "error": error or "后台处理失败"}
                            if self.revision == revision else None)

    def close(self):
        with self.lock:
            self.closing = True
            self.engine.close()
            worker = self.worker
        if worker:
            worker.join()
        with self.lock:
            self.exports.close()
