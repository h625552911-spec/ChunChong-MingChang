# SPDX-License-Identifier: MPL-2.0
"""Install pinned Windows CPython wheels without pip or running package code."""
import argparse
import base64
from contextlib import contextmanager
import csv
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import sysconfig
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib


LOCK = Path(__file__).resolve().with_name("runtime-lock.json")
LOCK_SHA256 = "06298f4cd4ca8c7608926742f81e1d95d7df11b273dd0644fa6393986852bd91"
ENVIRONMENTS = {".venv-app", ".venv-dsp", ".venv-align", ".venv-r2"}
SITE = "Lib/site-packages"
STORE = "work/portable/runtime-wheels"
PYTORCH = {"download.pytorch.org", "download-r2.pytorch.org"}
PYPI = {"files.pythonhosted.org"}
BLOCK = 1024 * 1024
HEX = re.compile("[a-f0-9]{64}")


class InstallError(RuntimeError):
    pass


def require(ok, message):
    if not ok:
        raise InstallError(message)


def _relative(name):
    parts = name.split("/")
    require(all(p not in ("", ".", "..") and not p.endswith((" ", "."))
                and not re.search(r'[<>:"\\|?*\x00-\x1f]', p)
                and not PureWindowsPath(p).is_reserved() for p in parts),
            "安装路径不安全")
    return name


def _url(url, hosts):
    parts = urllib.parse.urlsplit(url)
    require(parts.scheme == "https" and parts.netloc in hosts and not parts.fragment,
            "下载地址不是允许的官方来源")
    return parts


def load_lock():
    doc = json.loads(LOCK.read_bytes())
    canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    require(hashlib.sha256(canonical).hexdigest() == LOCK_SHA256, "运行库清单校验失败，请恢复原始清单")
    require((doc["version"], doc["python"], doc["platform"]) == (1, "cp311", "win_amd64"),
            "运行库清单版本不兼容")
    occupied = set()
    for wheel in doc["wheels"]:
        name = _relative(wheel["filename"])
        parts = _url(wheel["url"], PYTORCH if wheel["name"] == "torch" else PYPI)
        require("/" not in name and name.endswith(".whl") and wheel["bytes"] > 0
                and HEX.fullmatch(wheel["sha256"])
                and urllib.parse.unquote(parts.path.rsplit("/", 1)[-1]) == name,
                "wheel 来源或文件名无效")
        for env, spec in wheel["targets"].items():
            require(env in ENVIRONMENTS, "清单中的环境名称无效")
            for path, size, sha in spec["files"]:
                key = (env, _relative(path).casefold())
                require(key not in occupied and size >= 0 and HEX.fullmatch(sha)
                        and not key[1].endswith((".pth", ".exe", ".pyc"))
                        and key[1] not in ("sitecustomize.py", "usercustomize.py"),
                        "清单中存在冲突或不允许的文件")
                occupied.add(key)
    return doc["wheels"]


def _inspect(path, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    require(kind(info.st_mode) and not getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT and (directory or info.st_nlink == 1),
            "安装目标不是常规目录或文件，请检查重定向和链接")
    return info


def _root(root):
    root = Path(root).absolute()
    require(not root.drive.startswith("\\\\") and root.resolve(strict=True) == root
            and _inspect(root, True), "请使用本机解压目录")
    return root


def _dir(root, relative, create=False):
    folder = root
    for part in relative.split("/"):
        folder /= part
        if _inspect(folder, True) is None:
            if not create:
                return None
            folder.mkdir(exist_ok=True)
            require(_inspect(folder, True), "无法创建安装目录")
    return folder


def _matches(path, size, sha):
    info = _inspect(path)
    if info is None or info.st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == sha


def _missing(root, wheel):
    missing = {}
    for env, spec in wheel["targets"].items():
        folders = {}
        needed = []
        for item in spec["files"]:
            name, size, sha = item
            parent, _, leaf = name.rpartition("/")
            if parent not in folders:
                folders[parent] = _dir(root, f"{env}/{SITE}" + ("/"+parent if parent else ""))
            folder = folders[parent]
            if folder is None or not _matches(folder / leaf, size, sha):
                needed.append(item)
        if needed:
            missing[env] = needed
    return missing


def _record(spec):
    # Rebuild the installed RECORD for the selected subset, never upstream
    # paths to excluded files or scripts outside site-packages.
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    record = spec["dist_info"] + "/RECORD"
    for path, size, digest in spec["files"]:
        if path != record:
            b64 = base64.urlsafe_b64encode(bytes.fromhex(digest)).rstrip(b"=").decode()
            writer.writerow((path, "sha256=" + b64, size))
    writer.writerow((record, "", ""))
    return out.getvalue().encode("utf8")


def _members(archive, wanted):
    found = {}
    for info in archive.infolist():
        require(info.orig_filename == info.filename, "wheel 文件名异常")
        name = _relative(info.filename[:-1] if info.is_dir() else info.filename)
        if info.is_dir():
            continue
        parts = name.split("/", 2)
        if parts[0].endswith(".data"):
            if len(parts) != 3 or parts[1] not in {"purelib", "platlib"}:
                continue
            name = parts[2]
        if name not in wanted:
            continue
        mode = stat.S_IFMT(info.external_attr >> 16)
        require(name not in found and mode in (0, stat.S_IFREG) and not info.flag_bits & 1,
                "wheel 含重复、链接或加密的目标文件")
        found[name] = info
    return found


def _write_verified(src, dst, size, expected):
    digest = hashlib.sha256()
    total = 0
    with dst.open("xb") as out:
        while data := src.read(BLOCK):
            total += len(data)
            require(total <= size, "解压文件超过清单大小")
            digest.update(data)
            out.write(data)
    require(total == size and digest.hexdigest() == expected, "解压文件与运行库清单不符")


def _install(root, cache, path, wheel, missing):
    # Stage every missing member before publishing any part of this wheel.
    # Each replacement is atomic. An interruption can be repaired on rerun.
    wanted = {row[0] for items in missing.values() for row in items}
    with tempfile.TemporaryDirectory(prefix="stage-", dir=cache) as temp:
        staged = []
        with path.open("rb") as stream:
            require(os.fstat(stream.fileno()).st_size == wheel["bytes"]
                    and hashlib.file_digest(stream, "sha256").hexdigest() == wheel["sha256"],
                    "wheel 长度或 SHA-256 不符")
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                members = _members(archive, wanted)
                for env, items in missing.items():
                    spec = wheel["targets"][env]
                    for name, size, sha in items:
                        stage = Path(temp) / str(len(staged))
                        if name == spec["dist_info"] + "/RECORD":
                            src = io.BytesIO(_record(spec))
                        else:
                            info = members.get(name)
                            require(info is not None and info.file_size == size,
                                    f"wheel 中缺失或大小不符的文件 {name}")
                            src = archive.open(info)
                        with src:
                            _write_verified(src, stage, size, sha)
                        staged.append((stage, env, name))
        parents = {}
        for stage, env, name in staged:
            parent, _, leaf = name.rpartition("/")
            relative = f"{env}/{SITE}" + ("/"+parent if parent else "")
            if relative not in parents:
                parents[relative] = _dir(root, relative, create=True)
            target = parents[relative] / leaf
            _inspect(target)
            os.replace(stage, target)


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _url(newurl, PYTORCH | PYPI)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _receive(wheel, part, offset, timeout, emit):
    headers = {"Accept-Encoding": "identity", "User-Agent": "ChunChong-MingChang/1.0.1"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    size = wheel["bytes"]
    unit, label = (BLOCK, "MiB") if size >= BLOCK else (1024, "KiB")
    request = urllib.request.Request(wheel["url"], headers=headers)
    opener = urllib.request.build_opener(_Redirect())
    with opener.open(request, timeout=timeout) as response:
        _url(response.geturl(), PYTORCH | PYPI)
        if response.status == 206:
            if response.headers.get("Content-Range") != f"bytes {offset}-{size-1}/{size}":
                raise ValueError("range")
        elif response.status == 200:
            offset = 0  # The server ignored Range and returned a complete object.
        else:
            raise ValueError("status")
        length = response.headers.get("Content-Length")
        if ((length is not None and int(length) != size-offset)
                or response.headers.get("Content-Encoding", "identity") != "identity"):
            raise ValueError("length")
        info = _inspect(part)
        require(not offset or (info and info.st_size == offset), "断点文件已变化，请重试")
        last = time.monotonic()
        with part.open("ab" if offset else "wb") as out:
            while data := response.read(BLOCK):
                offset += len(data)
                if offset > size:
                    raise ValueError("length")
                out.write(data)
                if time.monotonic() - last >= 1.5 or offset == size:
                    emit(f"  {offset/unit:.1f} / {size/unit:.1f} {label}  {100*offset/size:.1f}%")
                    last = time.monotonic()
        if offset != size:
            # All received bytes are already in the partial. A dropped
            # connection should resume there, not restart a multi-GB wheel.
            raise http.client.IncompleteRead(b"", size - offset)


def _obtain(cache, wheel, timeout, retries, emit):
    local = cache / wheel["filename"]
    if _inspect(local):
        # A manually supplied complete wheel is never removed or overwritten.
        return local
    part = local.with_suffix(".whl.part")
    restart = False
    for attempt in range(retries + 1):
        info = _inspect(part)
        if info and info.st_size > wheel["bytes"]:
            raise InstallError("断点文件超出预期大小，请检查运行库缓存")
        offset = info.st_size if info and not restart else 0
        restart = False
        try:
            if offset < wheel["bytes"]:
                if offset:
                    emit(f"  续传起点 {offset:,} 字节")
                _receive(wheel, part, offset, timeout, emit)
            if _matches(part, wheel["bytes"], wheel["sha256"]):
                return part
            # A stale or corrupted complete partial cannot be resumed.
            part.unlink()
            reason = "下载校验不符"
        except urllib.error.HTTPError as exc:
            reason = f"HTTP {exc.code}"
            restart = exc.code == 416
            exc.close()
        except ValueError:
            reason = "服务器响应范围或长度不符"
            restart = True
        except (OSError, http.client.HTTPException):
            reason = "网络、响应长度或缓存写入异常"
        if attempt < retries:
            emit(f"  {reason}，正在重试 {attempt+1}/{retries}")
            time.sleep(min(2**attempt, 10))
    raise InstallError(f"{wheel['filename']} 下载失败（{reason}）。请检查网络和磁盘空间后重新启动续传。")


@contextmanager
def _writer(cache):
    path = cache / "install.lock"
    try:
        fd = os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY | getattr(os, "O_TEMPORARY", 0), 0o600)
    except FileExistsError:
        raise InstallError("已有运行库安装任务，请稍后重试") from None
    try:
        yield
    finally:
        os.close(fd)
        if os.name != "nt":
            path.unlink(missing_ok=True)


def ensure_runtime(root=None, *, check_only=False, progress=None, retries=3, timeout=45):
    if not (0 <= retries <= 10 and timeout > 0 and math.isfinite(timeout)):
        raise ValueError("重试次数须为 0 到 10，超时须为正数")
    root = _root(root if root is not None else LOCK.parent.parent)
    wheels = load_lock()
    emit = progress or (lambda message: None)
    pending = []
    emit(f"正在校验 {len(wheels)} 个运行库包")
    for index, wheel in enumerate(wheels, 1):
        if index % 10 == 0 or wheel["bytes"] >= 100 * BLOCK:
            emit(f"  核验 {index}/{len(wheels)}  {wheel['name']}")
        if _missing(root, wheel):
            pending.append(wheel)
    if check_only or not pending:
        return dict(ok=not pending, total=len(wheels), installed=[],
                    missing=[w["filename"] for w in pending])
    cache = _dir(root, STORE, create=True)
    done = []
    with _writer(cache):
        for index, wheel in enumerate(pending, 1):
            missing = _missing(root, wheel)
            if not missing:
                continue
            label = f"{wheel['name']} {wheel['version']}"
            emit(f"[{index}/{len(pending)}] {label}")
            path = _obtain(cache, wheel, timeout, retries, emit)
            emit(f"  正在校验并安装 {label}")
            _install(root, cache, path, wheel, missing)
            require(not _missing(root, wheel), f"{label} 安装后校验失败")
            done.append(wheel["filename"])
            if path.suffix == ".part":
                path.unlink()
    return dict(ok=True, total=len(wheels), installed=done, missing=[])


def main(argv=None):
    parser = argparse.ArgumentParser(description="安装或离线检查 Windows x64 运行库")
    parser.add_argument("--root", type=Path, default=LOCK.parent.parent, help="解压目录")
    parser.add_argument("--check", action="store_true", help="只读校验，不联网")
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=45)
    parser.add_argument("--json", action="store_true", help="仅输出 JSON 结果")
    args = parser.parse_args(argv)
    try:
        require(sys.version_info[:2] == (3, 11) and sysconfig.get_platform() == "win-amd64",
                "请使用包内的 Windows x64 Python 3.11")
        report = ensure_runtime(args.root, check_only=args.check, retries=args.retries,
                                timeout=args.timeout,
                                progress=None if args.json else lambda line: print(line, flush=True))
    except KeyboardInterrupt:
        print("已中断，可再次启动以续传。", file=sys.stderr)
        return 130
    except InstallError as exc:
        report = dict(ok=False, error=str(exc))
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile, zlib.error):
        report = dict(ok=False, error="安装失败，请检查运行库清单、磁盘空间、目录权限和文件占用。")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif report["ok"]:
        print(f'运行库校验通过，共 {report["total"]} 个包，本次安装 {len(report["installed"])} 个。')
    elif "error" in report:
        print(report["error"], file=sys.stderr)
    else:
        print(f'缺失或损坏 {len(report["missing"])} 个运行库包，请运行修复。', file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
