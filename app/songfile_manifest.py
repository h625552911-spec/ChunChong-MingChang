"""Closed v1 schema for embedded songs. All resource names are local identifiers."""
import json
import math
import re

from .audio import RATE, MAX_SECONDS

MAX_BYTES = 2 * 1024**3
MAX_MANIFEST = 16 * 1024**2
MAX_COVER = 12 * 1024**2
MAX_ASSETS = 40
CODECS = {"opus": "audio/ogg", "flac": "audio/flac"}
NAMES = {"inst": "instrumental.wav", "vocals": "vocals.wav", "backing": "backing.wav"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


def require(condition, message="单曲文件清单无效"):
    if not condition:
        raise ValueError(message)


def schema(value, fields):
    require(type(value) is dict and value.keys() == set(fields.split()))


def number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and math.isfinite(value)


def text(value, limit):
    return type(value) is str and len(value) <= limit and not _CONTROL.search(value)


def _unique(pairs):
    obj = {}
    for k, v in pairs:
        require(k not in obj, "单曲清单存在重复字段")
        obj[k] = v
    return obj


def _invalid(_):
    raise ValueError("清单含无效数字")


def loads(data):
    # Bound structure size before JSON turns a dense sequence of tokens into
    # Python objects. Timed pitch points dominate legitimate large manifests.
    require(len(data) <= MAX_MANIFEST and data.count(b'[') + data.count(b'{') <= 500_000
            and data.count(b',') <= 1_200_000, "单曲清单过大或过于复杂")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("单曲文件的 UTF-8 JSON 清单无效") from None


def _lyrics(lines, duration):
    require(type(lines) is list and len(lines) <= 4000, "单曲歌词行数无效")
    untimed, last, size = None, 0, 0
    for row in lines:
        schema(row, "text start end")
        s, a, b = row["text"], row["start"], row["end"]
        require(text(s, 200_000) and s.strip(), "单曲歌词文本无效")
        size += len(s)
        if untimed is None:
            untimed = a is None
        if untimed:
            require(a is None and b is None, "单曲歌词混用定时和未定时行")
        else:
            require(number(a,last,duration) and number(b,a,duration) and b>a, "单曲歌词时间无效")
            last = b
    require(size <= 200_000, "单曲歌词过长")


def _melody(value, duration):
    if value is None:
        return
    schema(value, "version duration notes curve")
    require(type(value["version"]) is int and value["version"] == 1
            and number(value["duration"],0,MAX_SECONDS)
            and abs(value["duration"]-duration) <= .02, "单曲旋律时长无效")
    notes,curve = value["notes"],value["curve"]
    require(type(notes) is list and len(notes) <= 100_000 and type(curve) is list
            and len(curve) <= 400_000, "单曲旋律数据过大")
    last = 0
    for note in notes:
        schema(note, "start end midi")
        a,b,m = note["start"],note["end"],note["midi"]
        require(number(a,last,duration) and number(b,a,duration+.000001) and a<b
                and type(m) is int and 0<=m<=127, "单曲音符无效")
        last = a
    last = 0
    for point in curve:
        require(type(point) is list and len(point)==2 and number(point[0],last,duration+.000001)
                and number(point[1],0,127), "单曲音高轨迹无效")
        last = point[0]


def validate(doc, *, plan=False):
    schema(doc,"format version title artist rate frames codec cover tracks lyrics melody assets")
    require(doc["format"]=="mingchang-song" and type(doc["version"]) is int and doc["version"]==1,
            "只支持鸣唱单曲 v1 格式")
    require(text(doc["title"],512) and doc["title"].strip() and text(doc["artist"],512),
            "单曲标题或歌手字段无效")
    frames, codec = doc["frames"],doc["codec"]
    require(type(doc["rate"]) is int and doc["rate"]==RATE and type(frames) is int
            and 0<frames<=MAX_SECONDS*RATE, "单曲采样率或帧数无效")
    require(type(codec) is str and codec in CODECS, "单曲编码须为 opus 或 flac")
    _lyrics(doc["lyrics"],frames/RATE)
    _melody(doc["melody"],frames/RATE)
    tracks, assets = doc["tracks"],doc["assets"]
    require(type(tracks) is list and 1<=len(tracks)<=13 and type(assets) is dict
            and len(assets)<=MAX_ASSETS, "单曲音轨或资源数无效")
    expect = {}
    if doc["cover"] is not None:
        require(doc["cover"]=="mc-a0", "封面资源编号无效")
        expect["mc-a0"]="image/jpeg"
    keys = set()
    for track in tracks:
        schema(track,"key inst vocals backing")
        key = track["key"]
        require(type(key) is int and -6<=key<=6 and key not in keys, "单曲调号无效或重复")
        keys.add(key)
        for field in NAMES:
            aid = track[field]
            if field=="backing" and aid is None:
                continue
            require(type(aid) is str and re.fullmatch(r"mc-a[0-9]{1,2}",aid)
                    and aid not in expect, "单曲资源引用无效或重复")
            expect[aid]=CODECS[codec]
    require(expect.keys()=={f"mc-a{i}" for i in range(len(expect))}, "单曲资源编号不连续")
    # Bound the eventual stereo float WAVs independently of container size.
    count = len(expect) - (doc["cover"] is not None)
    require((frames*8+4096)*count <= MAX_BYTES, "解码后的音轨合计超过 2 GiB")
    if plan:
        return
    require(assets.keys()==expect.keys(),"单曲清单资源不完整")
    total = 0
    for aid, mime in expect.items():
        item = assets[aid]
        schema(item,"mime bytes sha256")
        size,digest = item["bytes"],item["sha256"]
        limit = MAX_COVER if mime=="image/jpeg" else MAX_BYTES
        require(item["mime"]==mime and type(size) is int and 0<size<=limit
                and type(digest) is str and re.fullmatch("[a-f0-9]{64}",digest),
                "单曲资源类型、大小或校验值无效")
        total += 4*((size+2)//3)
    require(total<=MAX_BYTES,"单曲文件超过 2 GiB")
