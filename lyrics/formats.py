"""Bounded, local Unicode lyrics import. No audio analysis or text generation."""
from __future__ import annotations

import codecs
from html.entities import html5
import math
from numbers import Real
import re

__all__ = ["parse", "decode_bytes", "MAX_BYTES", "MAX_TEXT_CHARS", "MAX_LINES"]

MAX_BYTES = 1024 * 1024
MAX_TEXT_CHARS = 200_000
MAX_LINES = 4_000
MAX_LINE_CHARS = 4096
MAX_SOURCE_LINES = 20_000

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U000323af]")
_HEADER = re.compile(r"WEBVTT(?:[ \t].*)?\Z", re.I)
_META = re.compile(
    r"\[\s*(?:ar|ti|al|au|by|re|ve|length|id|la|lang|language|tool|kana|encoding|"
    r"artist|title|album|author|composer|lyricist|editor|version|source|hash|sign|"
    r"qq|total|t_time|bpm|key|date|genre|copyright|music|lyrics|作词|作曲|歌手|歌名|专辑)"
    r"\s*[:：][^\]]*\]", re.I)
_SECTION = re.compile(
    r"\[\s*(?:(?:pre[- ]?)?chorus|verse|refrain|intro|outro|bridge|instrumental|"
    r"interlude|solo|hook|break|副歌|主歌|前奏|尾奏|间奏|伴奏|纯音乐|过门|过渡|前副歌)"
    r"(?:\s*[0-9一二三四五六七八九十]+)?\s*\]", re.I)
_OFFSET = re.compile(r"\[\s*offset\s*[:：]\s*([+-]?[0-9]{1,9})\s*\]", re.I)
_OFFSET_HINT = re.compile(r"\[\s*offset\b", re.I)
_TIME_HINT = re.compile(r"[\[<]\s*(?:[+-]?[0-9]+\s*[:：]|[0-9]{1,3}[.,][0-9]{1,3}[\]>])")
_STAMP = re.compile(r"([0-9]{1,5}):([0-9]{1,2})(?:[.,]([0-9]{1,6})|:([0-9]{1,3})(?:[.,]([0-9]{1,6}))?)?")
_CAPTION_STAMP = re.compile(r"(?:([0-9]{1,4}):)?([0-9]{1,2}):([0-9]{1,2})(?:[.,]([0-9]{1,6}))?")
_CUE = re.compile(r"(\S+)\s*-->\s*([^\s]+)(?:[ \t]+.*)?")
_CUE_HINT = re.compile(r"[+-]?[0-9]{1,5}:[0-9:,.]{1,24}\s*(?:[-–—][ \t-]*>|→)")
_TAG = re.compile(
    r"</?(?:b|i|u|s|strike|font|strong|em|span|ruby|rt|c|v|lang|small|big|sub|sup|"
    r"bdi|bdo|div|p)(?=[.\s/>])[^<>]*>", re.I)
_BREAK = re.compile(r"<br\s*/?>", re.I)
_ASS = re.compile(r"\{\\[^{}]*\}")
_ENTITY = re.compile(r"&(?:#[0-9]{1,8}|#[xX][0-9a-fA-F]{1,6}|[a-zA-Z][a-zA-Z0-9]{1,31});")
_INLINE = re.compile(r"<\s*([+-]?[0-9][^<>\n]{0,30})>")
_WORD = re.compile(r"<\s*([0-9]+:[^<>]*)>|\[\s*([0-9]+:[^\[\]]*)\]")


def _unicode(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("歌词须为已解码的 Unicode 文本")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"歌词文本不能超过 {MAX_TEXT_CHARS} 个字符")
    if _CONTROL.search(text):
        raise ValueError("歌词包含非法控制字符，请检查文件编码")
    return text.removeprefix("\ufeff")


def decode_bytes(data: bytes) -> str:
    """Decode a text file strictly, removing only a leading Unicode BOM."""
    if not isinstance(data, bytes):
        raise ValueError("歌词文件须为字节数据")
    if len(data) > MAX_BYTES:
        raise ValueError("歌词文件不能超过 1 MiB")
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encodings = ("utf-32",)
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ("utf-16",)
    elif data.startswith(codecs.BOM_UTF8):
        encodings = ("utf-8-sig",)
    else:
        encodings = ("utf-8", "gb18030")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return _unicode(text)
    raise ValueError("歌词文件编码无法识别，请另存为 UTF-8 后导入")


def _bad_time(number):
    return ValueError(f"第 {number} 行时间格式或范围无效，请检查分、秒和小数")


def _detect(rows):
    if _HEADER.fullmatch(rows[0][1]):
        return "vtt"
    for _, row in rows:
        if _CUE_HINT.match(row) or ("-->" in row and ":" in row):
            # Headerless VTT clips often omit the hour field.
            if re.match(r"[0-9]{1,2}:[0-9]{2}\.[0-9]+\s*-->",row):
                return "vtt"
            return "srt"
        pos = 0
        while (tag := _META.match(row, pos)) is not None:
            pos = tag.end()
            while pos < len(row) and row[pos].isspace():
                pos += 1
        if _TIME_HINT.match(row, pos) or _OFFSET_HINT.match(row, pos):
            return "lrc"
    return "txt"


def _seconds(token, number, *, caption=False):
    """Return exact integer microseconds. LRC also accepts mm:ss:xx."""
    match = (_CAPTION_STAMP if caption else _STAMP).fullmatch(token.strip())
    if not match:
        raise _bad_time(number)
    if caption:
        h, m, s, frac = match.groups()
    else:
        m, s, frac, third, sub = match.groups()
        h = None
        if sub is not None:
            h, m, s, frac = m, s, third, sub
        elif third is not None:
            frac = third
    if int(s) >= 60 or (h is not None and int(m) >= 60):
        raise _bad_time(number)
    return ((int(h or 0)*60+int(m))*60+int(s))*1_000_000 + int((frac or "").ljust(6,"0"))


def _clean(value, number, *, caption=False):
    def inline(match):
        token = match.group(1)
        if ":" not in token:
            return match.group(0)
        _seconds(token, number, caption=caption)
        return ""

    def entity(match):
        raw = match[0]
        if not raw.startswith("&#"):
            # Exact names only. Do not convert the prefix of an unknown entity.
            return html5.get(raw[1:], raw)
        code = int(raw[3:-1],16) if raw[2] in "xX" else int(raw[2:-1])
        if not 0 < code <= 0x10ffff or 0xD800 <= code <= 0xDFFF:
            raise ValueError(f"第 {number} 行字符引用无效")
        return chr(code)

    value = _INLINE.sub(inline, value)
    value = _BREAK.sub("\n", value)
    value = _ASS.sub("", value)
    # Ruby pronunciation annotations duplicate the base text for alignment.
    parts, in_rt = [], False
    pos = 0
    for tag in _TAG.finditer(value):
        if not in_rt:
            parts.append(value[pos:tag.start()])
        name = tag.group().lower()
        if name.startswith("<rt"):
            in_rt = True
        elif name.startswith(("</rt", "</ruby")):
            in_rt = False
        pos = tag.end()
    if not in_rt:
        parts.append(value[pos:])
    value = _ENTITY.sub(entity, "".join(parts))
    value = "\n".join(line.strip() for line in value.splitlines() if line.strip())
    if _CONTROL.search(value):
        raise ValueError(f"第 {number} 行含非法控制字符")
    return "" if _SECTION.fullmatch(value) else value


def _plain(rows, warn):
    content = [s for _,s in rows if s and not _SECTION.fullmatch(s) and not _META.fullmatch(s)]
    if len(content) == 1:
        text = content[0]
        spans = list(re.finditer(r"\S+", text))
        han = len(_HAN.findall(text))
        # Only infer breaks in a single predominantly Han line. Preserve separators
        # inside grouped phrases and never split a run of Latin words into words.
        if (len(spans) >= 4 and han >= 12 and han*2 >= sum(len(m[0]) for m in spans)
                and sum(bool(_HAN.search(m[0])) for m in spans) >= 4):
            groups = []
            for m in spans:
                is_han = bool(_HAN.search(m[0]))
                if groups and not is_han and not groups[-1][2]:
                    groups[-1][1] = m.end()
                else:
                    groups.append([m.start(),m.end(),is_han])
            content = []
            i = 0
            while i < len(groups):
                start, end, chinese = groups[i]
                size = end-start
                i += 1
                while chinese and size < 6 and i < len(groups):
                    a,b,cjk = groups[i]
                    if not cjk or size+b-a > 14:
                        break
                    size += b-a
                    end = b
                    i += 1
                content.append(text[start:end])
            if len(content) > 1:
                warn("单行中文已按空格和短语长度分行，请核对分句")
    return [(s,None,None) for s in content]


def _lrc_body(value, number, first):
    """A trailing enhanced timestamp closes the line, unlike a word start."""
    pieces = []
    pos = 0
    previous = None
    for match in _WORD.finditer(value):
        stamp = _seconds(match[1] or match[2], number)
        if previous is not None and stamp < previous:
            raise ValueError(f"第 {number} 行逐字时间倒置")
        previous = stamp
        pieces.append(value[pos:match.start()])
        pos = match.end()
    pieces.append(value[pos:])
    body = _clean("".join(pieces), number)
    if _TIME_HINT.search(body):
        raise _bad_time(number)
    length = None
    if body and previous is not None and not value[pos:].strip():
        if previous <= first:
            raise ValueError(f"第 {number} 行逐字结束时间须晚于开始时间")
        length = previous-first
    return body, length


def _lrc(rows, duration, warn):
    events, offset = [], None
    expanded = 0
    for number, row in rows:
        if not row or _SECTION.fullmatch(row):
            continue
        stamps = []
        pos = 0
        while pos < len(row):
            meta = _META.match(row, pos)
            delta = _OFFSET.match(row, pos)
            if meta:
                pos = meta.end()
            elif delta:
                ms = int(delta.group(1))
                if offset is not None and offset != ms:
                    raise ValueError(f"第 {number} 行有冲突的 LRC 偏移量")
                offset = ms
                pos = delta.end()
            elif _OFFSET_HINT.match(row, pos):
                raise ValueError(f"第 {number} 行 LRC 偏移量须为整数毫秒")
            elif _TIME_HINT.match(row, pos) and (row[pos] == "[" or not stamps):
                close = "]" if row[pos] == "[" else ">"
                end = row.find(close,pos+1)
                if end < 0:
                    raise _bad_time(number)
                stamps.append(_seconds(row[pos+1:end],number))
                pos = end+1
            else:
                break
            while pos < len(row) and row[pos].isspace():
                pos += 1
        body = row[pos:]
        if not stamps:
            if not body:
                continue
            raise ValueError(f"第 {number} 行缺少有效的 LRC 行时间标签")
        body, length = _lrc_body(body,number,stamps[0])
        stamps = list(dict.fromkeys(stamps))
        expanded += len(stamps)*len(body)
        if expanded > MAX_TEXT_CHARS or len(events)+len(stamps) > MAX_SOURCE_LINES:
            raise ValueError("LRC 多时间标签展开后内容过多")
        events.extend((t,body,number,length) for t in stamps)

    grouped = {}
    for raw,body,number,length in events:
        us = raw + (offset or 0)*1000
        finish = (us+length)/1_000_000 if length is not None else None
        if us < 0:
            warn("LRC 偏移后早于开头的时间已移至 0 秒")
            us = 0
            if finish is not None and finish <= 0:
                raise ValueError(f"第 {number} 行偏移后完全位于歌曲开始之前")
        start = us/1_000_000
        if duration is not None and start >= duration:
            if body:
                raise ValueError(f"第 {number} 行起点超出歌曲时长")
            continue
        group = grouped.setdefault(us,[])
        if body:
            group.append((body,finish))
    times = sorted(grouped)
    lines = []
    for i,t in enumerate(times):
        # Empty timestamps close a preceding phrase, without becoming a lyric.
        if group := grouped[t]:
            end = times[i+1]/1_000_000 if i+1 < len(times) else duration
            if all(f is not None for _,f in group):
                explicit = max(f for _,f in group)
                if end is not None and explicit > end:
                    warn("逐字结束时间已截至下一时间标记或歌曲结尾")
                else:
                    end = explicit
            lines.append(("\n".join(body for body,_ in group), t/1_000_000, end))
    return lines


def _captions(rows, duration, warn, vtt):
    lines = []
    i = 0
    if rows and _HEADER.fullmatch(rows[0][1]):
        i += 1
        while i < len(rows) and rows[i][1].lower().startswith(
                ("kind:", "language:", "x-timestamp-map=", "region:", "style:")):
            i += 1
    while i < len(rows):
        number, row = rows[i]
        if not row:
            i += 1
            continue
        if vtt and (row in ("STYLE","REGION","NOTE") or row.startswith(("NOTE ","NOTE\t"))):
            while i < len(rows) and rows[i][1]:
                i += 1
            continue
        if "-->" not in row:
            if (i+1 >= len(rows) or "-->" not in rows[i+1][1]
                    or not (vtt or row.isdecimal())):
                raise ValueError(f"第 {number} 行缺少有效的字幕时间范围")
            i += 1
            number,row = rows[i]
        timing = _CUE.fullmatch(row)
        if not timing:
            raise _bad_time(number)
        start, end = (_seconds(tok,number,caption=True)/1_000_000 for tok in timing.groups())
        if end <= start:
            raise ValueError(f"第 {number} 行字幕结束时间必须晚于开始时间")
        i += 1
        body = []
        while i < len(rows) and rows[i][1]:
            n, value = rows[i]
            if "-->" in value or (value.isdecimal() and i+1 < len(rows) and "-->" in rows[i+1][1]):
                break
            if _CUE_HINT.match(value):
                raise _bad_time(n)
            body.append(value)
            i += 1
        text = _clean("\n".join(body),number,caption=True)
        if not text:
            continue
        if duration is not None:
            if start >= duration:
                raise ValueError(f"第 {number} 行起点超出歌曲时长")
            if end > duration:
                end = duration
                warn("字幕结束时间已截至歌曲结尾")
        lines.append((text,start,end))
    # The player and timing editor use a single active cue. Keep all texts at
    # simultaneous starts, then trim any overlap at the following real start.
    grouped = {}
    for body,start,end in lines:
        grouped.setdefault(start,[]).append((body,end))
    starts = sorted(grouped)
    result = []
    for i,start in enumerate(starts):
        group = grouped[start]
        if len(group)>1:
            warn("同起点的字幕已合并为多行")
        end = max(stop for _,stop in group)
        if i+1 < len(starts) and end > starts[i+1]:
            end = starts[i+1]
            warn("重叠字幕的结束时间已截至下一条起点")
        result.append(("\n".join(body for body,_ in group),start,end))
    return result


def parse(text: str, fmt: str = "auto", duration: float | None = None) -> dict:
    """Return format, display/alignment lines and a non-content warning string."""
    text = _unicode(text)
    if not isinstance(fmt,str) or fmt.lower() not in ("auto","lrc","vtt","srt","txt"):
        raise ValueError("歌词格式须为 auto、lrc、srt、vtt 或 txt")
    if duration is not None:
        if (isinstance(duration,bool) or not isinstance(duration,Real)
                or not 0 < duration <= 1e12 or not math.isfinite(duration)):
            raise ValueError("歌曲时长须为有限正数")
        duration = float(duration)
    rows = text.splitlines()
    if len(rows) > MAX_SOURCE_LINES:
        raise ValueError(f"源文本不能超过 {MAX_SOURCE_LINES} 行")
    rows = [(n,s.strip()) for n,s in enumerate(rows,1)]
    first = next((i for i,(_,s) in enumerate(rows) if s),len(rows))
    rows = rows[first:]
    if not rows:
        raise ValueError("歌词文本为空")
    fmt = fmt.lower()
    warnings = []
    def warn(message):
        if message not in warnings:
            warnings.append(message)
    if fmt == "auto":
        fmt = _detect(rows)
    if fmt == "txt":
        entries = _plain(rows,warn)
    elif fmt == "lrc":
        entries = _lrc(rows,duration,warn)
    else:
        entries = _captions(rows,duration,warn,fmt=="vtt")
    if not entries:
        raise ValueError("文件中没有可用的歌词正文")
    if len(entries) > MAX_LINES:
        raise ValueError(f"歌词不能超过 {MAX_LINES} 行")
    if any(len(body)>MAX_LINE_CHARS for body,_,_ in entries):
        raise ValueError(f"单条歌词不能超过 {MAX_LINE_CHARS} 个字符，请先分行")
    return {"format":fmt, "lines":[{"text":body,"start":a,"end":b} for body,a,b in entries],
            "warning":"。".join(warnings)}
