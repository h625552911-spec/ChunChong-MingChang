"""Stream a MingChang song v1. Imported HTML is data only, never rendered."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile

from . import songfile_media as media
from .share_shell import MARKER, SHELL_LIMIT as _SHELL, build_shell
from .songfile_manifest import (CODECS, MAX_ASSETS, MAX_BYTES, MAX_MANIFEST,
                                NAMES, loads, number, require, schema, validate)

_PREFIX = b'<script type="application/octet-stream" id="'
_OPEN = re.compile(re.escape(_PREFIX) + rb'(mc-(?:a[0-9]{1,2}|manifest))">')
_END = b'</script>'
_CHUNK = 3 * 256 * 1024


def _local(path, directory=False):
    path=Path(path).absolute()
    require(not path.drive.startswith("\\\\") and ".." not in path.parts,
            "单曲文件须使用本机路径")
    info=path.lstat()
    require((stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            and not getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
            and path.resolve(strict=True)==path,
            "单曲文件或工作目录不能是重定向路径")
    return path


def _start(aid):
    return _PREFIX+aid.encode("ascii")+b'">'


def _write_asset(out,aid,path,mime):
    size=path.stat().st_size
    require(0<size and out.tell()+4*((size+2)//3)+128<=MAX_BYTES, "单曲 HTML 超过 2 GiB")
    out.write(_start(aid))
    sha=hashlib.sha256()
    count=0
    with path.open('rb') as source:
        while block:=source.read(_CHUNK):
            count+=len(block)
            require(count<=size, "导出期间资源发生变化")
            sha.update(block)
            out.write(base64.b64encode(block))
    require(count==size, "导出期间资源发生变化")
    out.write(_END+b'\n')
    return dict(mime=mime,bytes=count,sha256=sha.hexdigest())


def _plan(title,artist,frames,tracks,lyrics,melody,cover,codec):
    require(type(tracks) is list and 1<=len(tracks)<=13, "请选择一个或多个调号")
    assets=[]
    def add(path,gain):
        aid=f"mc-a{len(assets)}"
        assets.append((aid,_local(path),gain))
        return aid
    doc=dict(format="mingchang-song",version=1,title=title,artist=artist,rate=48000,
             frames=frames,codec=codec,cover=add(cover,None) if cover is not None else None,
             tracks=[],lyrics=lyrics,melody=melody,assets={})
    for track in tracks:
        schema(track,"key inst vocals backing gain")
        gain=track["gain"]
        require(number(gain,0,1) and gain>0 and (track["key"]==0 or gain==1),
                "预制调号应使用单位增益，原调需要统一的有效播放增益")
        item=dict(key=track["key"])
        for field in NAMES:
            path=track[field]
            item[field]=None if field=="backing" and path is None else add(path,gain)
        doc["tracks"].append(item)
    validate(doc,plan=True)
    return doc, assets


def pack(target: Path, *, title, artist, frames, tracks, lyrics, melody, cover, codec):
    """Encode to a new local HTML path and return the embedded manifest."""
    target=Path(target).absolute()
    require(not target.drive.startswith("\\\\") and ".." not in target.parts,
            "导出目标须使用本机路径")
    if os.path.lexists(target):
        raise FileExistsError(target)
    _local(target.parent,directory=True)
    doc,resources=_plan(title,artist,frames,tracks,lyrics,melody,cover,codec)
    before,after=build_shell().split(MARKER)
    with tempfile.TemporaryDirectory(dir=target.parent,prefix=".mc-pack-") as tmp:
        stage=Path(tmp)
        result=stage/"song.html"
        with result.open("xb") as output:
            output.write(before)
            if not before.endswith(b"\n"):
                output.write(b"\n")
            for aid,path,gain in resources:
                if gain is None:
                    media.jpeg(path)
                    doc["assets"][aid]=_write_asset(output,aid,path,"image/jpeg")
                else:
                    current=stage/"audio"
                    media.encode(path,current,codec,gain,frames)
                    doc["assets"][aid]=_write_asset(output,aid,current,CODECS[codec])
                    current.unlink()
            validate(doc)
            raw=json.dumps(doc,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf8")
            loads(raw)
            block=_start("mc-manifest")+base64.b64encode(raw)+_END+b"\n"
            require(output.tell()+len(block)+len(after)<=MAX_BYTES,"单曲 HTML 超过 2 GiB")
            output.write(block)
            output.write(after)
        # Windows rename fails atomically if another writer claimed this name.
        if os.name=="nt":
            result.rename(target)
        else:
            os.link(result,target)
    return doc


def _index(f):
    """Locate exact record lines with bounded reads. Do not tokenize or run the shell."""
    sections={}
    shell=0
    while True:
        start=f.tell()
        head=f.readline(256)
        if not head:
            break
        token=head.lstrip(b" \t")
        match=_OPEN.match(token)
        if not match:
            require(not token.startswith(_PREFIX+b"mc-"),"单曲资源标签无效")
            while head:
                shell+=len(head)
                require(shell<=_SHELL,"单曲 HTML 外壳过大")
                if head.endswith(b'\n'):
                    break
                head=f.readline(65536)
            continue
        aid=match[1].decode("ascii")
        require("mc-manifest" not in sections and
                (aid=="mc-manifest" or (len(sections)<MAX_ASSETS and aid==f"mc-a{len(sections)}")),
                "单曲资源顺序错误或编号重复")
        pos=start+len(head)-len(token)+match.end()
        f.seek(pos)
        while True:
            begin=f.tell()
            chunk=f.readline(1024**2)
            require(bool(chunk),"单曲资源意外截断")
            split=chunk.find(b'<')
            if split<0:
                require(not chunk.endswith(b'\n'),"单曲资源含意外换行")
                continue
            length=begin+split-pos
            require(length>0 and not length%4,"单曲资源 Base64 长度异常")
            f.seek(begin+split)
            require(f.read(len(_END))==_END and f.readline(3) in (b"\n",b"\r\n",b""),
                    "单曲资源标签未正确结束")
            sections[aid]=(pos,length)
            break
    require("mc-manifest" in sections and len(sections)>=3,"文件不是有效的鸣唱单曲 HTML")
    return sections


def _binary(encoded,final=True):
    try:
        raw=base64.b64decode(encoded,validate=True)
    except binascii.Error:
        raise ValueError("单曲资源 Base64 无效") from None
    if b'=' in encoded:
        require(final and base64.b64encode(raw)==encoded,"单曲资源 Base64 填充无效")
    return raw


def _extract(f,section,meta,target):
    pos,remaining=section
    f.seek(pos)
    check=hashlib.sha256()
    size=0
    with target.open("xb") as out:
        while remaining:
            block=f.read(min(remaining,1024**2))
            require(bool(block),"单曲资源不完整")
            remaining-=len(block)
            data=_binary(block,not remaining)
            size+=len(data)
            require(size<=meta["bytes"],"单曲资源长度不符")
            check.update(data)
            out.write(data)
    require(size==meta["bytes"] and check.hexdigest()==meta["sha256"], "单曲资源校验失败")


def _unpack(f,stage):
    sections=_index(f)
    pos,length=sections.pop("mc-manifest")
    require(length<=4*((MAX_MANIFEST+2)//3),"单曲清单过大")
    f.seek(pos)
    doc=loads(_binary(f.read(length)))
    validate(doc)
    assets=doc["assets"]
    require(sections.keys()==assets.keys(),"单曲实际资源与清单不符")
    for aid,meta in assets.items():
        require(sections[aid][1]==4*((meta["bytes"]+2)//3),"单曲资源声明长度不符")
    largest=max(v["bytes"] for v in assets.values())
    count=len(assets)-(doc["cover"] is not None)
    cover_size=assets["mc-a0"]["bytes"] if doc["cover"] is not None else 0
    required=(doc["frames"]*8+4096)*count+largest+cover_size+16*1024**2
    require(shutil.disk_usage(stage).free>=required,"磁盘剩余空间不足，无法解码单曲")
    if doc["cover"] is not None:
        image=stage/"cover.jpg"
        _extract(f,sections["mc-a0"],assets["mc-a0"],image)
        media.jpeg(image)
    for track in doc["tracks"]:
        folder=stage/str(track["key"])
        folder.mkdir()
        for field,filename in NAMES.items():
            aid=track[field]
            if aid is None:
                continue
            compressed=stage/"audio"
            _extract(f,sections[aid],assets[aid],compressed)
            media.decode(compressed,folder/filename,doc["codec"],doc["frames"])
            compressed.unlink()
    return doc


def unpack(source: Path, directory: Path) -> dict:
    """Validate all assets and decode into an existing, empty local directory."""
    source=_local(source)
    directory=_local(directory,directory=True)
    require(not any(directory.iterdir()),"单曲解码目录必须为空")
    with source.open("rb") as f:
        size=os.fstat(f.fileno()).st_size
        require(0<size<=MAX_BYTES,"单曲 HTML 为空或超过 2 GiB")
        with tempfile.TemporaryDirectory(dir=directory,prefix=".mc-read-") as tmp:
            stage=Path(tmp)
            doc=_unpack(f,stage)
            require(os.fstat(f.fileno()).st_size==size,"读取时单曲文件发生变化")
            for entry in list(stage.iterdir()):
                entry.rename(directory/entry.name)
    return doc
