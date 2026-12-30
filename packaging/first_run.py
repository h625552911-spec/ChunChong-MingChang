# SPDX-License-Identifier: MPL-2.0
"""Windows first install and local launch for the portable single-directory package."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile


VERSION = "1.0.1"
FLAGS = ("-I", "-B", "-X", "utf8")
WORK = Path("work/portable")
MARKER = WORK / "installed.json"
PENDING = WORK / "start.pending"
STAGES = (
    ("download_runtime.py", "运行库"),
    ("download_ffmpeg.py", "FFmpeg"),
    ("download_models.py", "模型和配置"),
)
LAUNCHERS = {"启动.bat": "start", "停止.bat": "stop", "自检.bat": "check", "修复.bat": "repair"}


class LaunchError(RuntimeError):
    pass


def marker_bytes():
    """Only seed this marker in a fully installed, verified distribution."""
    return (json.dumps({"version": VERSION, "complete": True}, separators=(",", ":")) + "\n").encode("ascii")


def bat(action):
    """Return an ASCII-only Windows launcher, including the final CRLF."""
    if action not in LAUNCHERS.values():
        raise ValueError("Unknown launcher")
    lines = [
        "@echo off",
        "rem SPDX-License-Identifier: MPL-2.0",
        "setlocal DisableDelayedExpansion",
        "chcp 65001 >nul",
        'cd /d "%~dp0" || goto fail',
        (r'"%~dp0python-base\python.exe" -I -B -X utf8 "%~dp0packaging\first_run.py" '
         r'--root "%~dp0." ' + action + " %*"),
        "if errorlevel 1 goto fail",
    ]
    if action in ("check", "repair"):
        lines.append('if "%~1"=="" pause')
    lines.extend(["exit /b 0", ":fail", "echo Operation failed. Please check the message above.",
                  'if "%~1"=="" pause', "exit /b 1"])
    return ("\r\n".join(lines) + "\r\n").encode("ascii")


def batch_files():
    return {name: bat(action) for name, action in LAUNCHERS.items()}


def _local(root, relative, *, directory=False, optional=False):
    """Reject redirected package components before using an executable or marker."""
    target = root / relative
    path = root
    for part in Path(relative).parts:
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            if optional and path == target:
                return path
            raise LaunchError(f"安装包缺少 {relative}，请完整解压后重试。") from None
        kind = stat.S_ISDIR if directory or path != target else stat.S_ISREG
        if (not kind(info.st_mode) or stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise LaunchError(f"安装包内的 {relative} 必须是普通本地路径。")
    return target


def _work(root):
    for name in (Path("work"), WORK):
        _local(root, name, directory=True, optional=True).mkdir(exist_ok=True)
        _local(root, name, directory=True)


def _complete(root):
    marker = _local(root, MARKER, optional=True)
    try:
        with marker.open("rb") as f:
            raw = f.read(4097)
        if len(raw) > 4096:
            return False
        obj = json.loads(raw)
        return isinstance(obj, dict) and obj.get("version") == VERSION and obj.get("complete") is True
    except (FileNotFoundError, ValueError, RecursionError):
        return False


def _atomic(path, data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".install-", delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def _claim(root, name):
    """Nonblocking Windows byte lock, automatically released after interruption."""
    import msvcrt

    path = _local(root, WORK / name, optional=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            yield False
            return
        try:
            yield True
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _execute(root, script, args):
    python = _local(root, "python-base/python.exe")
    entry = _local(root, script)
    return subprocess.run([python, *FLAGS, entry, *args], cwd=root).returncode


def _bootstrap(root, action, options):
    result = _execute(root, "bootstrap.py", [action, *options])
    if result:
        if action == "stop":
            raise LaunchError("停止未完成，请确认后台任务状态后重试。")
        raise LaunchError("播放器启动或自检未完成，请查看上方提示。若组件缺失，请停服后双击「修复.bat」。")


def _install(root):
    # Never hold the application's lifetime or command lock during downloads.
    with _claim(root, "instance.lock") as idle:
        if not idle:
            raise LaunchError("播放器还在运行或正在收尾，请先双击「停止.bat」，待退出后重试。")
    for name, _ in STAGES:
        _local(root, Path("packaging") / name)
    marker = _local(root, MARKER, optional=True)
    marker.unlink(missing_ok=True)
    print(f"春虫鸣唱 {VERSION} 正在核验本地组件。缺少的文件将从上游下载，已通过校验的文件会复用。",
          flush=True)
    for index, (name, label) in enumerate(STAGES, 1):
        print(f"[{index}/{len(STAGES)}] 检查并补齐{label}…", flush=True)
        code = _execute(root, Path("packaging") / name, ["--root", str(root)])
        if code:
            raise LaunchError(f"{label}安装未完成（退出码 {code}）。请检查上方提示、网络和剩余空间，"
                              "再双击「启动.bat」或「修复.bat」重试。")
    _atomic(marker, marker_bytes())
    print(f"春虫鸣唱 {VERSION} 安装完成，后续启动可离线使用。", flush=True)


def run(root, action, options):
    root = Path(root).resolve(strict=True)
    if not root.is_dir() or root.drive.startswith("\\\\"):
        raise LaunchError("请先将完整安装包解压到可写的本地目录。")
    _local(root, "python-base/python.exe")
    _local(root, "bootstrap.py")
    _work(root)
    if action == "stop":
        # The bootstrap stop path must work even with a broken or busy installer.
        try:
            _local(root, PENDING, optional=True).unlink(missing_ok=True)
        except (OSError, LaunchError):
            pass
        _bootstrap(root, "stop", options)
        return

    with _claim(root, "first_run.lock") as acquired:
        if not acquired:
            if action == "start":
                print("已有安装或启动任务，请查看先前窗口的进度。本次不会重复启动。", flush=True)
                return
            raise LaunchError("已有安装或启动任务，请稍后重试。")
        complete = _complete(root)
        if action == "check":
            if not complete:
                raise LaunchError("本版本还没有完成安装。请先运行「启动.bat」或「修复.bat」。")
            _bootstrap(root, "check", options)
            return
        if action == "repair" or not complete:
            pending = None
            if action == "start":
                pending = _local(root, PENDING, optional=True)
                _atomic(pending, b"start\n")
            try:
                _install(root)
                if pending is not None:
                    try:
                        pending.unlink()
                    except FileNotFoundError:
                        print("已收到停止请求，本次安装完成后不再自动启动。", flush=True)
                        return
            finally:
                if pending is not None:
                    pending.unlink(missing_ok=True)
        elif action == "install":
            print(f"春虫鸣唱 {VERSION} 已安装。", flush=True)
        if action == "start":
            _bootstrap(root, "start", options)


def main(argv=None):
    parser = argparse.ArgumentParser(description="春虫鸣唱便携版", allow_abbrev=False)
    parser.add_argument("--root", type=Path, default=Path(__file__).absolute().parents[1],
                        help="解压后的应用根目录")
    parser.add_argument("action", nargs="?", default="start",
                        choices=("start", "stop", "check", "install", "repair"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-tray", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    options = []
    if args.no_browser:
        options.append("--no-browser")
    if args.no_tray:
        options.append("--no-tray")
    if args.port is not None:
        if not 0 <= args.port <= 65535:
            parser.error("端口须在 0 至 65535 之间")
        options.extend(["--port", str(args.port)])
    try:
        run(args.root, args.action, options)
        return 0
    except LaunchError as exc:
        print(f"操作未完成。{exc}", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("操作已中断。再次运行可核验并复用已完成的组件。", file=sys.stderr, flush=True)
    except (OSError, ValueError, RuntimeError):
        print("无法访问安装目录或运行包内程序，请确认已完整解压、目录可写且磁盘空间充足，再重试。",
              file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
