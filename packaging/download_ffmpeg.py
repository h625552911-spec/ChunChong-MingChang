# SPDX-License-Identifier: MPL-2.0
"""Install the pinned Gyan Windows x64 FFmpeg tools using Python 3.11 alone.

Upstream release and independent checksum locations:
https://github.com/GyanD/codexffmpeg/releases/tag/9.1
https://api.github.com/repos/GyanD/codexffmpeg/releases/tags/9.1
https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip.sha256
FFmpeg source: https://github.com/FFmpeg/FFmpeg/commit/74e4393595
Gyan's GPL v3 build is downloaded with its own LICENSE and README.txt.
"""

import argparse
import hashlib
import http.client
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

VERSION = "9.1"
PREFIX = f"ffmpeg-{VERSION}-essentials_build"
URLS = (
    f"https://github.com/GyanD/codexffmpeg/releases/download/{VERSION}/{PREFIX}.zip",
    f"https://www.gyan.dev/ffmpeg/builds/packages/{PREFIX}.zip",
)
HOSTS = {"github.com", "release-assets.githubusercontent.com",
         "objects.githubusercontent.com", "www.gyan.dev"}
ZIP_SIZE = 119467219
ZIP_SHA256 = "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd"
LICENSE = (35147, "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903")
FILES = {
    "bin/ffmpeg.exe": (110590976, "ed8f66cb877087a96f5bbb40a2944f0e764f2ad8870d5cb647360d912e62bc07"),
    "bin/ffprobe.exe": (110374912, "df0199f606faa88e9ad192732a7c3987acfb647663534c297772e17730611a08"),
    "README.txt": (43002, "693a04eb542211fceb84169b073578311c0fed751d716ff90806e0818c71e780"),
    "LICENSE": LICENSE,
}
# Accept an intact existing Gyan full build. Never fetch it or mix versions.
LEGACY = {
    "bin/ffmpeg.exe": (129639424, "7b6c9796f3525653bbb85cbf6bf9db4f9c72efa955d8608c37e7e35189b1cc15"),
    "bin/ffprobe.exe": (129532416, "0790588776d433402ec504c948d8a69260904250cd601c175ee04c95d2721c9c"),
    "README.txt": (39680, "87ed92b2c806dc531e02c4aab4bfe85a02be921f4b3286566340462d4e9819fd"),
    "LICENSE": LICENSE,
}
BLOCK = 1024 * 1024


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc.lower() not in HOSTS:
            raise OSError("不接受非上游下载地址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _destination(root):
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise RuntimeError("请指定已解压的程序根目录。")
    folder = root / "ffmpeg"
    for path in (folder, folder / "bin", *(folder / name for name in FILES)):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        directory = path == folder or path == folder / "bin"
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if not expected(info.st_mode) or (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise RuntimeError("ffmpeg 目录含重定向或文件类型异常，请检查解压位置。")
    return folder


def _matches(folder, files):
    for name, (size, digest) in files.items():
        path = folder / name
        if not path.is_file() or path.stat().st_size != size:
            return False
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                return False
    return True


def installed(root):
    """Return the verified version or None. This never accesses the network."""
    folder = _destination(root)
    if _matches(folder, FILES):
        return VERSION
    if _matches(folder, LEGACY):
        return "2022-12-29-git-d39b34123d"
    return None


def _fetch(url, path):
    req = Request(url, headers={"User-Agent": "ChunChong-MingChang/1.0.1",
                                "Accept-Encoding": "identity"})
    digest = hashlib.sha256()
    count = 0
    progress = 10
    with build_opener(_Redirect()).open(req, timeout=60) as response:
        if response.status != 200 or response.headers.get("Content-Length") not in (None, str(ZIP_SIZE)):
            raise OSError("上游文件大小不符")
        with path.open("wb") as output:
            while block := response.read(BLOCK):
                count += len(block)
                if count > ZIP_SIZE:
                    raise OSError("下载文件超出预期大小")
                digest.update(block)
                output.write(block)
                if count * 100 >= progress * ZIP_SIZE:
                    print(f"  FFmpeg 下载进度 {progress}%", flush=True)
                    progress += 10
    if count != ZIP_SIZE or digest.hexdigest() != ZIP_SHA256:
        raise OSError("下载校验失败")


def _download(path):
    for attempt in range(3):
        url = URLS[attempt % len(URLS)]
        print(f"从 {urlsplit(url).hostname} 下载 FFmpeg {VERSION}（约 114 MiB，第 {attempt + 1} 次）",
              flush=True)
        try:
            _fetch(url, path)
            return
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, PermissionError) or getattr(exc, "errno", None) == 28:
                raise
            if attempt == 2:
                raise RuntimeError("FFmpeg 下载或 SHA-256 校验失败，请检查网络或代理后重新启动。") from None
            print("下载或校验失败，稍后自动重试。", flush=True)
            time.sleep(2 ** attempt)


def _extract(archive, stage):
    (stage / "bin").mkdir(parents=True)
    with ZipFile(archive) as z:
        for name, (size, _) in FILES.items():
            member = z.getinfo(f"{PREFIX}/{name}")
            if member.file_size != size:
                raise RuntimeError("FFmpeg 压缩包内容与锁定版本不符。")
            with z.open(member) as source, (stage / name).open("xb") as output:
                shutil.copyfileobj(source, output, BLOCK)
    if not _matches(stage, FILES):
        raise RuntimeError("FFmpeg 解压文件校验失败，请检查磁盘后重新启动。")


def ensure(root):
    """Install missing tools, preserving unrelated files. Return the verified version."""
    version = installed(root)
    if version:
        print(f"FFmpeg 和 FFprobe {version} 已校验，跳过下载。", flush=True)
        return version
    root = Path(root).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix=".ffmpeg-", dir=root) as temp:
        archive = Path(temp) / "download.zip"
        stage = Path(temp) / "ffmpeg"
        _download(archive)
        print("FFmpeg 压缩包校验通过，正在提取并核对工具和许可。", flush=True)
        _extract(archive, stage)
        folder = _destination(root)
        if not folder.exists():
            stage.rename(folder)
        else:
            (folder / "bin").mkdir(exist_ok=True)
            for name in FILES:
                os.replace(stage / name, folder / name)
    if installed(root) != VERSION:
        raise RuntimeError("FFmpeg 安装校验失败，请重新启动。")
    print(f"FFmpeg 和 FFprobe {VERSION} 安装完成。", flush=True)
    return VERSION


def main(argv=None):
    parser = argparse.ArgumentParser(description="安装或离线检查 Windows x64 版 FFmpeg 和 FFprobe。")
    parser.add_argument("--root", required=True, type=Path, help="解压后的程序根目录")
    parser.add_argument("--check", action="store_true", help="仅检查本地文件，不联网、不写入")
    args = parser.parse_args(argv)
    try:
        if args.check:
            version = installed(args.root)
            if not version:
                raise RuntimeError("FFmpeg 文件缺失或校验失败，请重新启动以完成安装。")
            print(f"FFmpeg 和 FFprobe {version} 校验通过。", flush=True)
        else:
            ensure(args.root)
        return 0
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr, flush=True)
    except (OSError, BadZipFile, KeyError):
        print("FFmpeg 安装或读取失败，请检查目录权限、磁盘空间和文件占用后重试。", file=sys.stderr, flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
