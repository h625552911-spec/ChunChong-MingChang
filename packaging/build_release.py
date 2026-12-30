# SPDX-License-Identifier: MPL-2.0
"""Build the Windows x64 first-install ZIP from a trusted 1.0.1 source tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import runpy
import stat
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.0.1"
PREFIX = "ChunChong/"
BASE_LOCK = "packaging/python-base.lock.json"
FIRST_RUN = "packaging/first_run.py"
BATCH_NAMES = {"启动.bat", "停止.bat", "自检.bat", "修复.bat"}
ENVS = ("app", "dsp", "align", "r2")
EXES = ("python.exe", "pythonw.exe")
QWEN = ("__init__.py", "configuration_qwen3_asr.py", "korean_dict_jieba.dict",
        "modeling_qwen3_asr.py", "processing_qwen3_asr.py", "LICENSE")

# Exact names only. Never discover files by walking an existing installation.
FILES = {
    "": "LICENSE BRANDING.md THIRD-PARTY.md README.md MODELS.md VERSION",
    "docs": "player.png",
    "licenses": "Apache-2.0.txt GPL-3.0.txt",
    "third_party": "BS-RoFormer-MIT.txt Kim-LICENSE.txt RoFormer-LICENSE.txt",
    "third_party/qwen_alignment_core": "LICENSE",
    "packaging": """
        download_runtime.py runtime-lock.json download_ffmpeg.py
        download_models.py models.json 来源清单.txt
    """,
    "app": """
        __init__.py __main__.py audio.py batch.py client.py controller.py launch.py
        library.py lyric_jobs.py lyrics_store.py mcp.py routes.py server.py
        share_library.py share_shell.py songfile.py songfile_manifest.py
        songfile_media.py transfer.py tray.py tray_stats.py tray_win.py
    """,
    "app/share_assets": "offline.js player.html routing.js",
    "engine": "__init__.py native.py player.py windows.py",
    "dsp": "__init__.py __main__.py common.py levels.py melody.py pitch.py pitch_inputs.py",
    "dsp/signalsmith": "__init__.py time.dll",
    "dsp/signalsmith/licenses": """
        COPYING.MinGW-w64-runtime.txt COPYING.winpthreads.txt
        LLVM-MinGW.txt linear-MIT.txt stretch-MIT.txt
    """,
    "lyrics": "__init__.py formats.py",
    "lyrics/alignment": """
        __init__.py __main__.py acoustic.py neural.py neural_qwen.py segments.py timing.py
    """,
    "web": """
        index.html player.css guide.css lyrics.css transfer.css
        app.js guide.js lyrics.js melody.js transfer.js
    """,
    "separation": "__init__.py __main__.py kim.py kim_spec.py runtime.py",
    "separation/harmony": "__init__.py __main__.py levels.py network.py production.py",
    "separation/round2": "__init__.py gpu.py",
    "separation/round2/_roformer": """
        LICENSE __init__.py attend.py device_utils.py mel_band_roformer.py rotary.py
    """,
}

# Destination -> source. The aligner is installed where its private interpreter
# imports it. Also retain the original license path used in THIRD-PARTY.md.
RELOCATE = {
    "bootstrap.py": "packaging/bootstrap.py",
    "使用说明.txt": "packaging/使用说明.txt",
    **{f".venv-align/Lib/site-packages/qwen_alignment_core/{file}":
       f"third_party/qwen_alignment_core/{file}" for file in QWEN},
    **{f".venv-r2/Lib/site-packages/{file}": f"packaging/r2/{file}"
       for file in ("_chunchong_gpu.py", "chunchong_gpu.pth")},
}

# Development-only source references in THIRD-PARTY.md stay clickable without
# shipping a compiler helper or vendored headers in the first-install ZIP.
SOURCE_LINKS = ("dsp/signalsmith/time.cpp", "dsp/signalsmith/rebuild.py",
                "dsp/signalsmith/include/signalsmith-stretch.h",
                "dsp/signalsmith/include/signalsmith-linear/fft.h",
                "dsp/signalsmith/include/signalsmith-linear/stft.h")


def release_notice(raw):
    base = f"https://github.com/h625552911-spec/ChunChong-MingChang/blob/v{VERSION}/"
    for path in SOURCE_LINKS:
        raw = raw.replace(f"]({path})".encode(), f"]({base}{path})".encode())
    return raw


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe_name(name):
    """Require an unambiguous portable relative name, including on Windows."""
    require(isinstance(name, str) and name.isprintable()
            and not re.search(r'[\\:*?"<>|]', name)
            and all(part and not part.endswith((" ", ".")) and not PureWindowsPath(part).is_reserved()
                    for part in name.split("/")), "不安全的相对文件名")
    return name


def directory(path):
    absolute = Path(os.path.abspath(path))
    require(absolute.is_dir() and absolute.resolve(strict=True) == absolute,
            "输入或输出目录不存在，或使用了重定向")
    return absolute


def source_file(root, name):
    path = root / safe_name(name)
    try:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                and path.resolve(strict=True) == path, f"文件不是独立的本地普通文件 {name}")
    except OSError:
        raise ValueError(f"缺少或无法读取 {name}") from None
    return path


def _unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len({k.casefold() for k, _ in pairs}) == len(pairs),
            "Python 清单含有重复文件名")
    return obj


def base_files(raw):
    files = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    require(isinstance(files, dict) and len(files) == 671, "Python 文件清单不完整")
    required = {"LICENSE.txt", *EXES, "python3.dll", "python311.dll",
                "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"}
    launchers = {"Lib/venv/scripts/nt/" + name for name in EXES}
    require(required | launchers <= files.keys(), "Python 清单缺少解释器、许可或环境启动器")
    for name, digest in files.items():
        safe_name(name)
        require(name in required or name in launchers
                or (name.startswith("Lib/") and name.endswith((".py", ".txt"))
                    and not {"site-packages", "__pycache__"}.intersection(name.casefold().split("/")))
                or (name.startswith("DLLs/") and name.endswith((".pyd", ".dll"))),
                "Python 清单含有范围外的文件")
        require(isinstance(digest, str) and re.fullmatch("[a-f0-9]{64}", digest),
                "Python 清单含有无效的 SHA-256")
    return files


def _batches(script):
    files = runpy.run_path(str(script))["batch_files"]()
    require(isinstance(files, dict) and files.keys() == BATCH_NAMES, "首装入口未生成预期的四个批处理")
    for raw in files.values():
        require(isinstance(raw, bytes) and raw.isascii() and raw.endswith(b"\r\n")
                and b"\n" not in raw.replace(b"\r\n", b""), "批处理须为 ASCII CRLF")
    return files


def entries(root, python_base):
    """Yield explicit members in a stable order, independent of directory metadata."""
    require(source_file(root, "VERSION").read_text("utf-8-sig").strip() == VERSION,
            "构建脚本与源码版本不一致")
    lock = source_file(root, BASE_LOCK).read_bytes()
    runtime = base_files(lock)
    first = source_file(root, FIRST_RUN)
    launcher = first.read_bytes()
    batches = _batches(first)
    require(first.read_bytes() == launcher, "首装入口在构建期间发生变化")
    yield BASE_LOCK, lock
    yield FIRST_RUN, launcher
    yield from sorted(batches.items())
    for folder, names in sorted(FILES.items()):
        for leaf in sorted(names.split()):
            name = f"{folder}/{leaf}" if folder else leaf
            raw = source_file(root, name).read_bytes()
            yield name, release_notice(raw) if name == "THIRD-PARTY.md" else raw
    for dest, name in sorted(RELOCATE.items()):
        yield dest, source_file(root, name).read_bytes()
    for name, digest in sorted(runtime.items()):
        raw = source_file(python_base, name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == digest, f"Python 文件校验失败 {name}")
        yield "python-base/" + name, raw
        for exe in EXES:
            if name == "Lib/venv/scripts/nt/" + exe:
                for env in ENVS:
                    yield f".venv-{env}/Scripts/{exe}", raw


def write_archive(stream, members):
    seen = set()
    expected = {}
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        for rel, raw in members:
            name = PREFIX + safe_name(rel)
            require(name.casefold() not in seen, f"打包路径重复 {rel}")
            seen.add(name.casefold())
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            with z.open(info, "w", force_zip64=True) as out:
                out.write(raw)
            expected[name] = hashlib.sha256(raw).digest()
    stream.seek(0)
    with zipfile.ZipFile(stream) as z:
        require(z.namelist() == list(expected), "ZIP 文件清单不一致")
        for name, digest in expected.items():
            with z.open(name) as item:
                require(hashlib.file_digest(item, "sha256").digest() == digest,
                        f"ZIP 回读校验失败 {name}")
    stream.seek(0)
    return hashlib.file_digest(stream, "sha256").hexdigest()


def build(root, python_base, output):
    root, base = directory(root), directory(python_base)
    output = Path(output)
    dest = directory(output.parent) / safe_name(output.name)
    require(dest.suffix.lower() == ".zip" and not os.path.lexists(dest),
            "请选择尚不存在的新 .zip 文件")
    stream = tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".part", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            digest = write_archive(stream, entries(root, base))
        if os.name == "nt":
            tmp.rename(dest)  # Windows refuses to replace a competing destination.
        else:
            os.link(tmp, dest)
        return digest
    finally:
        tmp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="离线组装春虫鸣唱 Windows x64 首装 ZIP")
    parser.add_argument("--python-base", required=True, type=Path, help="已解压发行版的 python-base 目录")
    parser.add_argument("--output", required=True, type=Path, help="尚不存在的 .zip 文件")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 11):
        parser.error("请使用 Python 3.11")
    try:
        digest = build(ROOT, args.python_base, args.output)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"构建失败：{exc}\n")
    print(f"{digest}  {args.output.name}")


if __name__ == "__main__":
    main()
