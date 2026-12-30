"""Install or verify the pinned ChunChong-MingChang models using Python 3.11.

Kim Mel-Band RoFormer by Kimberley Jensen, Karaoke by aufr33 and viperx,
Qwen3-ForcedAligner-0.6B by the Qwen team. YAMLs from python-audio-separator.
This module's MPL-2.0 applies to the downloader. See MODELS.md for third-party
attribution and terms. No checkpoint is loaded or executed by this module.
"""
# SPDX-License-Identifier: MPL-2.0
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "models.json"
MANIFEST_SHA256 = "c380d1814bfb6abcca10ae999ba5ef11cb7260b63eb0d6d17cf8ad311d7ae08c"
GROUPS = ("kim", "harmony", "alignment")
CHUNK = 1024 * 1024


class ModelError(Exception):
    """A user-facing error without machine paths, tokens or redirect URLs."""


def load_manifest() -> list[dict]:
    """Verify filenames, URLs, lengths and SHA-256 pins before any file writes."""
    try:
        with MANIFEST.open("rb") as f:
            data = json.loads(f.read(65536))
            if f.read(1):
                raise ValueError
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        if hashlib.sha256(canonical).hexdigest() != MANIFEST_SHA256:
            raise ValueError
        return data["files"]
    except (OSError, ValueError, RecursionError):
        raise ModelError("模型清单缺失或不匹配，请恢复同一版本的下载脚本和 models.json。") from None


class _Redirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        host = target.hostname or ""
        trusted = (host in {"huggingface.co", "github.com", "release-assets.githubusercontent.com",
                            "objects.githubusercontent.com"} or host.endswith((".hf.co", ".huggingface.co")))
        if (target.scheme != "https" or target.username is not None
                or target.port not in (None, 443) or not trusted):
            raise ModelError("上游重定向地址不在允许的 HTTPS 域名中。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _inspect(path, *, directory=False, partial=False):
    """Keep writes inside the installation, even on NTFS junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or
            (partial and info.st_nlink != 1)):
        raise ModelError("模型目录或文件类型异常，请检查路径、链接和临时文件。")
    return info.st_size


def _verified(path, item):
    if _inspect(path) != item["size"]:
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == item["sha256"]


def _request(item, offset, timeout):
    headers = {"User-Agent": "ChunChong-MingChang/1.0.1", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    # Always obtain a fresh redirect from the pinned URL. Signed CDN links expire.
    # urllib's standard ProxyHandler and HTTPSHandler keep the system proxy
    # discovery, certificate store and host checks, including on Windows.
    return build_opener(_Redirects()).open(Request(item["url"], headers=headers), timeout=timeout)


def _receive(item, part, offset, timeout, emit):
    total = item["size"]
    with _request(item, offset, timeout) as response:
        headers = response.headers
        if headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ModelError("服务器返回了非原始编码，无法校验模型。")
        if response.status == 206:
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("Content-Range", ""))
            if not match or tuple(map(int, match.groups())) != (offset, total - 1, total):
                raise ModelError("续传范围不匹配，已保留原有下载进度。")
        elif response.status == 200:
            # Some servers ignore Range. Never append a full response to a prefix.
            offset = 0
        else:
            raise ModelError(f"上游响应异常 HTTP {response.status}。")
        length = headers.get("Content-Length")
        if length is not None and length != str(total - offset):
            raise ModelError("上游文件大小与固定版本不符。")
        done = offset
        emit("downloading", done)
        next_update = time.monotonic() + .5
        with part.open("r+b" if offset else "wb") as f:
            if offset and f.seek(0, os.SEEK_END) != offset:
                raise ModelError("下载进度被其他进程修改，请只运行一个下载器。")
            while done < total:
                chunk = response.read(min(CHUNK, total - done))
                if not chunk:
                    raise ModelError("连接提前结束，可重新运行续传。")
                # Keep an oversized response from leaving a complete-looking
                # prefix that would be eligible for publication on the next run.
                if done + len(chunk) == total and response.read(1):
                    raise ModelError("上游数据超出预期文件长度。")
                f.write(chunk)
                done += len(chunk)
                if time.monotonic() >= next_update:
                    emit("downloading", done)
                    next_update = time.monotonic() + .5
            f.flush()
            os.fsync(f.fileno())
        emit("downloading", done)


def _describe(exc):
    if isinstance(exc, ModelError):
        return str(exc)
    if isinstance(exc, HTTPError):
        exc.close()
        return f"上游返回 HTTP {exc.code}，请检查网络和下载地址。"
    if isinstance(exc, (URLError, TimeoutError, http.client.HTTPException, ConnectionError)):
        return "下载连接失败，请检查网络、代理、证书或稍后重试。"
    return "无法读写模型文件，请检查可用空间和目录权限。"


def _install(path, item, emit, retries, timeout):
    part = path.with_name(path.name + ".part")
    restart = False
    for attempt in range(retries + 1):
        size = _inspect(part, partial=True) or 0
        try:
            if size == item["size"] and _verified(part, item):
                # A previous run may have stopped immediately before publication.
                os.replace(part, path)
                return
            offset = size if not restart and size < item["size"] else 0
            restart = False
            _receive(item, part, offset, timeout, emit)
            if not _verified(part, item):
                raise ModelError("SHA-256 校验失败，未安装收到的文件。")
            os.replace(part, path)
            return
        except (OSError, ModelError, http.client.HTTPException) as exc:
            reason = _describe(exc)
            if isinstance(exc, HTTPError):
                restart = exc.code == 416
                if exc.code in (401, 404, 410):
                    raise ModelError(reason) from None
            if attempt == retries:
                raise ModelError(reason) from None
            emit("retry", _inspect(part, partial=True) or 0, reason)
            time.sleep(min(2 ** attempt, 15))


def ensure_models(root=None, *, only=None, check_only=False, progress=None, retries=3, timeout=45):
    """Return a verification report. root is the install root, not its models directory.

    only is a model name or iterable. progress receives individual event dictionaries.
    check_only performs no writes, directory creation or network access.
    """
    root = HERE.parent if root is None else Path(root).resolve()
    groups = set(GROUPS if only is None else [only] if isinstance(only, str) else only)
    if not groups or not groups.issubset(GROUPS):
        raise ValueError("模型名称应为 kim、harmony 或 alignment。")
    if not isinstance(retries, int) or not 0 <= retries <= 20 or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("重试次数应在 0 到 20 之间，超时时间须大于零。")
    if not root.is_dir():
        raise ModelError("请选择已存在的安装根目录。")
    report = dict(ok=True, verified=[], downloaded=[], missing=[], invalid=[], errors={})
    for item in load_manifest():
        if item["model"] not in groups:
            continue
        name, total = item["path"], item["size"]
        path = root / name

        def emit(event, done=0, message=""):
            if progress:
                progress(dict(event=event, model=item["model"], path=name, done=done,
                              total=total, message=message))

        reason = ""
        status = "invalid"
        try:
            emit("checking")
            for directory in (root / "models", path.parent):
                if _inspect(directory, directory=True) is None and not check_only:
                    directory.mkdir(exist_ok=True)
                    _inspect(directory, directory=True)
            if _inspect(path) is None:
                status = "missing"
            if _verified(path, item):
                report["verified"].append(name)
                emit("verified", total)
                continue
            if not check_only:
                _install(path, item, emit, retries, timeout)
                report["downloaded"].append(name)
                report["verified"].append(name)
                emit("downloaded", total)
                continue
        except (ModelError, OSError) as exc:
            reason = report["errors"][name] = _describe(exc)
        report["ok"] = False
        report[status].append(name)
        emit(status, 0, reason)
    return report


def _show(event):
    names = {"checking": "检查", "verified": "已校验", "downloaded": "已安装",
             "missing": "缺失", "invalid": "校验失败", "retry": "准备重试", "downloading": "下载"}
    label = names[event["event"]]
    if event["event"] == "downloading":
        label += f' {event["done"] / event["total"]:.1%}'
    print(f'{label}  {event["path"]}  {event["message"]}'.rstrip(), file=sys.stderr, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="下载或校验春虫鸣唱 1.0.1 的模型和配置。")
    parser.add_argument("--root", type=Path, help="安装根目录，默认使用脚本所在 packaging 的上级目录")
    parser.add_argument("--only", nargs="+", choices=GROUPS, help="只处理指定模型")
    parser.add_argument("--check", action="store_true", help="仅离线校验，不写入文件")
    parser.add_argument("--retries", type=int, default=3, help="每份文件的额外重试次数")
    parser.add_argument("--timeout", type=float, default=45, help="网络操作超时秒数")
    parser.add_argument("--json", action="store_true", help="只向标准输出写入 JSON 结果")
    args = parser.parse_args(argv)
    try:
        report = ensure_models(args.root, only=args.only, check_only=args.check,
                               retries=args.retries, timeout=args.timeout,
                               progress=None if args.json else _show)
    except ValueError as exc:
        parser.error(str(exc))
    except (ModelError, OSError) as exc:
        report = dict(ok=False, verified=[], downloaded=[], missing=[], invalid=[],
                      errors={"setup": _describe(exc)})
        if not args.json:
            print(report["errors"]["setup"], file=sys.stderr)
    except KeyboardInterrupt:
        print("已停止，可重新运行续传。", file=sys.stderr)
        return 130
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f'校验通过 {len(report["verified"])} 份，本次安装 {len(report["downloaded"])} 份。')
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
