"""Relocatable Windows entry point. Only the start action can open a browser."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import traceback


ROOT = Path(__file__).resolve().parent
BASE = ROOT / "python-base"
WORK = ROOT / "work/portable"
ACTIVE = WORK / "active.json"
LOG = WORK / "startup.log"
STOP = WORK / "stop.flag"
ENVS = ("app", "dsp", "align", "r2")
FLAGS = ("-I", "-B", "-X", "utf8")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _retry_sharing(operation, *args, **kwargs):
    """A concurrent Windows open, rename or delete can briefly deny access."""
    for attempt in range(41):
        try:
            return operation(*args, **kwargs)
        except PermissionError:
            if attempt == 40:
                raise
            time.sleep(.025)


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data.encode("utf-8"))
    try:
        _retry_sharing(os.replace, tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def python(name):
    return ROOT / f".venv-{name}/Scripts/python.exe"


def prepare():
    require(Path(sys.base_prefix).resolve() == BASE and sys.version_info[:3] == (3, 11, 5),
            "请从解压后的文件夹中运行批处理，检查 python-base 是否完整")
    cfg = f"home = {BASE}\r\ninclude-system-site-packages = false\r\nversion = 3.11.5\r\n"
    for name in ENVS:
        folder = python(name).parent.parent
        for exe in ("python.exe", "pythonw.exe"):
            path = folder / "Scripts" / exe
            require(path.resolve() == path and path.is_file() and
                    path.read_bytes() == (BASE / "Lib/venv/scripts/nt" / exe).read_bytes(),
                    f"{folder.name} 启动文件异常，请完整解压 ZIP")
        atomic(folder / "pyvenv.cfg", cfg)
    for name in ("library", "work/app"):
        (ROOT / name).mkdir(parents=True, exist_ok=True)


def environment():
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PYTHON", "VIRTUAL_ENV", "CONDA_", "HF_", "SEP_R2_",
                                        "SEPARATION_", "TORCH_", "TRANSFORMERS_", "__PYVENV_"))}
    windows = Path(os.environ["SystemRoot"])
    ff = ROOT / "ffmpeg/bin"
    env.update(PATH=os.pathsep.join(map(str, (ff, BASE, windows / "System32", windows))),
               PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               SEP_R2_LIB=str(ROOT / ".venv-align/Lib/site-packages"),
               SEPARATION_FFMPEG=str(ff / "ffmpeg.exe"), HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               TOKENIZERS_PARALLELISM="false", DO_NOT_TRACK="1")
    for key, subdir in {"TEMP": "tmp", "TMP": "tmp", "XDG_CACHE_HOME": "cache",
                        "HF_HOME": "hf", "TORCH_HOME": "torch", "MPLCONFIGDIR": "mpl",
                        "CUDA_CACHE_PATH": "cuda", "NUMBA_CACHE_DIR": "numba"}.items():
        path = WORK / subdir
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    return env


@contextmanager
def locked(name, timeout=0):
    """A Windows byte-range lock is released by the OS even on process death."""
    deadline = time.monotonic() + timeout
    with (WORK / name).open("a+b") as handle:
        handle.seek(0)
        while True:
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(.1)
        try:
            yield True
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def running():
    with locked("instance.lock") as acquired:
        return not acquired


def current():
    """Never connect to a port to guess its owner. Require both local records."""
    try:
        record = json.loads(_retry_sharing(ACTIVE.read_text, "utf-8"))
        port = record["port"]
        if (type(port) is int and 1 <= port <= 65535 and
                type(record["pid"]) is int and isinstance(record["nonce"], str)):
            owner = ROOT / "work/app" / f"server-{port}.json"
            identity = json.loads(_retry_sharing(owner.read_text, "utf-8"))
            if (identity["pid"] == record["pid"] and identity["nonce"] == record["nonce"]
                    and running()):
                return record
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return None


def _stop_requested(nonce):
    try:
        return STOP.read_text("utf-8") == nonce
    except (OSError, UnicodeError):
        # An unreadable flag is never authority to stop. Poll again next tick.
        return False


def watch(server, nonce, done):
    while not done.wait(.25):
        if _stop_requested(nonce) and not done.is_set():
            server.request_shutdown()
            return


def serve(port, no_tray=False):
    # Hold the lifetime lock through Controller.close(), including pending work.
    with locked("instance.lock", 3) as acquired:
        require(acquired, "本目录的播放器已在运行")
        _retry_sharing(ACTIVE.unlink, missing_ok=True)
        _retry_sharing(STOP.unlink, missing_ok=True)
        from app.controller import Controller
        from app.library import Library
        from app.launch import run_server
        from engine import Engine
        nonce = os.environ.pop("CHUNCHONG_LAUNCH_ID")
        done = threading.Event()

        def ready(server):
            threading.Thread(target=watch, args=(server, nonce, done), daemon=True).start()
            atomic(ACTIVE, json.dumps(dict(pid=os.getpid(), port=server.server_port, nonce=nonce)))

        def draining():
            done.set()
            _retry_sharing(ACTIVE.unlink, missing_ok=True)

        try:
            run_server(Controller(Library(ROOT), Engine()), port, nonce=nonce,
                       no_tray=no_tray, fallback=True, ready=ready, stopping=draining)
        finally:
            draining()
            _retry_sharing(STOP.unlink, missing_ok=True)


def start(port, no_browser, no_tray=False):
    if running():
        record = current()
        require(record and not STOP.exists(), "本目录的播放器正在启动或收尾，请稍后重试")
    else:
        prepare()
        nonce = secrets.token_hex(16)
        with LOG.open("wb") as log:
            cmd = [python("app"), *FLAGS, __file__, "_serve", "--port", str(port)]
            if no_tray:
                cmd.append("--no-tray")
            proc = subprocess.Popen(cmd,
                                    cwd=ROOT, env=dict(environment(), CHUNCHONG_LAUNCH_ID=nonce),
                                    creationflags=subprocess.CREATE_NO_WINDOW,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 90
        while True:
            require(proc.poll() is None, "播放器未能启动，请双击自检.bat，详情见 work\\portable\\startup.log")
            record = current()
            # The venv redirector may keep a separate parent process.
            if record and record["nonce"] == nonce:
                break
            require(time.monotonic() < deadline, "启动时间过长，请稍后再双击启动或查看启动日志")
            time.sleep(.1)
    url = f"http://127.0.0.1:{record['port']}/"
    print("春虫鸣唱已启动", url, flush=True)
    if not no_browser:
        try:
            os.startfile(url)
        except OSError as exc:
            raise RuntimeError(f"默认浏览器未打开，请将 {url} 复制到浏览器地址栏") from exc


def stop():
    if not running():
        print("本目录的播放器没有运行。")
        return
    record = current()
    if record and not _stop_requested(record["nonce"]):
        atomic(STOP, record["nonce"])
    deadline = time.monotonic() + 90
    while running():
        require(time.monotonic() < deadline, "仍在等待后台任务结束。请保留文件夹，稍后重试停止。")
        time.sleep(.2)
    print("本目录的播放器已停止。")


def check_songfile():
    """Exercise both encoders, the standalone template and the data-only reader."""
    import numpy as np
    import soundfile as sf
    from app import songfile
    frames = 24000
    tone = np.sin(2 * np.pi * 440 * np.arange(frames) / 48000)
    with tempfile.TemporaryDirectory(prefix="音频自检 ", dir=WORK / "tmp") as location:
        tmp = Path(location)
        require(tmp.resolve().parent == WORK / "tmp", "自检目录不可重定向")
        track = dict(key=0, gain=1.0)
        for i, name in enumerate(("inst", "vocals", "backing"), 1):
            path = tmp / f"{name}.wav"
            sf.write(path, np.column_stack((tone, tone)) * (.02 * i), 48000, subtype="FLOAT")
            track[name] = path
        for codec in ("opus", "flac"):
            target = tmp / (codec + ".html")
            folder = tmp / codec
            folder.mkdir()
            doc = songfile.pack(target, title="离线自检", artist="", frames=frames, tracks=[track],
                                lyrics=[], melody=None, cover=None, codec=codec)
            require(songfile.unpack(target, folder) == doc, f"单曲 {codec} 回读失败")
        print("三轨单曲 HTML 的 Opus 和 FLAC 导出与回读通过")


def probe(name):
    require(Path(sys.prefix) == python(name).parent.parent and Path(sys.base_prefix) == BASE,
            f"{name} 解释器未正确重定位")
    require(all(Path(p).is_relative_to(ROOT) for p in sys.path), f"{name} 存在包外依赖路径")
    if name == "app":
        import _sounddevice  # CFFI declarations only. Never import sounddevice here.
        import engine
        from app import server
        from app.audio import _tool
        for tool in ("ffmpeg", "ffprobe"):
            exe = Path(_tool(tool))
            require(exe == ROOT / "ffmpeg/bin" / (tool + ".exe"), f"{tool} 不在包内")
            subprocess.run([exe, "-version"], check=True, timeout=20, stdout=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        dlls = Path(sys.prefix) / "Lib/site-packages/_sounddevice_data/portaudio-binaries"
        versions = {
            "libportaudio64bit-asio.dll": "e38618a0cb83a0287bee3b8bd68a710ae0d34178217ef4fa21ed56f765111943",
            "libportaudio64bit.dll": "ec080194f01e4095c7fb43dbd7ed05af922c5b34295056a9ff56782741d65481",
        }
        for lib, expected in versions.items():
            require(hashlib.sha256((dlls / lib).read_bytes()).hexdigest() == expected, f"校验失败 {lib}")
        require("sounddevice" not in sys.modules, "驱动应按需初始化")
        check_songfile()
    elif name == "dsp":
        import numpy as np
        from dsp import pitch
        from dsp.melody import analyse
        from dsp.signalsmith import shift
        from lyrics.alignment import acoustic
        tone = .1 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)
        x = np.column_stack((tone, tone)).astype("f4")
        y = shift(x, 3)
        peak = int(np.argmax(abs(np.fft.rfft(y[:, 0]))))
        curve = analyse(x)["curve"]
        require(y.shape == x.shape and np.isfinite(y).all() and abs(peak - 523) < 3,
                "Signalsmith 变调自检失败")
        require(len(curve) > 30 and abs(np.median([p[1] for p in curve]) - 69) < .1,
                "旋律提取自检失败")
        print(f"离线纯音 440 Hz → {peak} Hz，旋律 {len(curve)} 帧")
    elif name == "align":
        from lyrics.alignment import neural_qwen
        neural_qwen.configure()
        neural_qwen.verify_assets()
        from qwen_alignment_core import Qwen3ASRForConditionalGeneration, Qwen3ASRProcessor
        from soynlp.tokenizer import LTokenizer
        import nagisa_utils, _dynet
    else:
        from separation import runtime
        runtime.configure()
        from separation.harmony import production
        from separation import kim, kim_spec
        for file, expected in ((kim_spec.WEIGHTS, kim_spec.MODEL["sha256"]),
                               (kim_spec.CONFIG, kim_spec.MODEL["config_sha256"]),
                               (production.WEIGHT, production.MODEL_SHA),
                               (production.CONFIG, production.CONFIG_SHA)):
            require(file.is_relative_to(ROOT) and production.sha(file) == expected,
                    f"模型校验失败 {file.name}")
    if name in ("align", "r2"):
        import torch
        require(not torch.cuda.is_initialized(), "自检不应打开 CUDA 上下文")
        require(Path(torch.__file__).is_relative_to(ROOT / ".venv-align/Lib/site-packages"),
                "未使用包内共享 Torch")
    print(f".venv-{name} 通过")


def check():
    prepare()
    env = environment()
    env["CUDA_VISIBLE_DEVICES"] = "-1"
    for name in ENVS:
        print(f"正在检查 .venv-{name} …", flush=True)
        subprocess.run([python(name), *FLAGS, __file__, "_probe", "--env", name],
                       cwd=ROOT, env=env, check=True, timeout=240)
    print("离线自检通过。未开启音频设备，未执行 GPU 推理。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("start", "stop", "check", "_serve", "_probe"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--port", default=17861, type=int)
    parser.add_argument("--env", choices=ENVS)
    args = parser.parse_args()
    require(0 <= args.port <= 65535, "端口需在 0 至 65535 范围")
    os.chdir(ROOT)
    WORK.mkdir(parents=True, exist_ok=True)
    if args.action in ("_serve", "_probe"):
        sys.path.insert(0, str(ROOT))
        if args.action == "_serve":
            serve(args.port, args.no_tray)
        else:
            probe(args.env)
        return
    with locked("command.lock", 100) as acquired:
        require(acquired, "另一个操作仍在进行，请稍后再试")
        if args.action == "start":
            start(args.port, args.no_browser, args.no_tray)
        elif args.action == "stop":
            stop()
        else:
            require(not running(), "请先停止本目录中的播放器再自检")
            check()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("春虫鸣唱运行失败。", exc, file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
