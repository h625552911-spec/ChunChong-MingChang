"""Run from the project root with the app virtual environment."""
import argparse
import json
from pathlib import Path
import sys

from .client import Client
from .launch import serve_source as serve, start_source, stop_source
from . import __version__
from .lyrics_store import FORMATS, LANGUAGES
from .server import PORT, live_server

ROOT = Path(__file__).resolve().parents[1]


def parser():
    p = argparse.ArgumentParser(prog="mingchang", description="春虫鸣唱 · 本地播放器")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--port", type=int, help="仅回环地址，默认 17861")
    sub = p.add_subparsers(dest="command", required=True)
    for command, help_ in [("start", "后台启动或重新打开本目录的播放器"),
                           ("serve", "启动 Web 和本机 API，保持前台运行")]:
        form = sub.add_parser(command, help=help_)
        form.add_argument("--port", type=int, default=argparse.SUPPRESS, help="指定本机端口，0 自动分配")
        form.add_argument("--no-tray", action="store_true", help="本次启动禁用托盘图标")
        form.add_argument("--no-browser", action="store_true", help="不打开浏览器，前台模式默认如此")
    stop = sub.add_parser("stop", help="正常关闭本地服务")
    stop.add_argument("--port", type=int, default=argparse.SUPPRESS)
    for command, help_ in [
        ("state", "读取状态"), ("devices", "手动刷新设备，可能初始化驱动"),
        ("play", "播放"), ("pause", "暂停"), ("separate", "分离当前歌曲"),
        ("harmony", "将 Kim 总人声分离为主唱和和声"),
        ("melody", "分析旋律"), ("mcp", "通过标准输入输出提供 MCP 工具")]:
        sub.add_parser(command, help=help_)
    sub.add_parser("import", help="导入本地音频或已有演唱 HTML").add_argument("path", type=Path)
    prepare = sub.add_parser("prepare", help="导入音频并在本机制作伴奏和选定内容")
    prepare.add_argument("path", type=Path)
    prepare.add_argument("--harmony", action="store_true", help="分离主唱与和声")
    prepare.add_argument("--no-melody", dest="melody", action="store_false", help="跳过旋律分析")
    prepare.add_argument("--keys", type=int, nargs="+", default=[], help="预制调号，原调自动包含")
    prepare.add_argument("--lyrics", help="歌词文件路径，- 表示标准输入")
    prepare.add_argument("--format", choices=("auto",*FORMATS))
    prepare.add_argument("--language", choices=LANGUAGES)
    export = sub.add_parser("export", help="在后台制作单曲演唱 HTML，用 state 查询结果")
    export.add_argument("id", help="曲库歌曲 ID")
    export.add_argument("--keys", type=int, nargs="+", required=True, help="导出调号，原调为 0")
    export.add_argument("--codec", choices=("opus","flac"), default="opus")
    download = sub.add_parser("download", help="保存已完成的演唱 HTML，不覆盖已有文件")
    download.add_argument("token", help="state 中的 export.id")
    download.add_argument("path", type=Path)
    sub.add_parser("select", help="选择曲库歌曲").add_argument("id")
    sub.add_parser("seek", help="定位到秒").add_argument("seconds", type=float)
    sub.add_parser("pitch", help="变调 -6 到 6").add_argument("semitones", type=int)
    mix = sub.add_parser("mix", help="伴奏、总人声或主唱、可选和声的线性增益 0 到 1")
    mix.add_argument("inst", type=float)
    mix.add_argument("vocals", type=float)
    mix.add_argument("backing", type=float, nargs="?",
                     help="三轨时省略则和声随主唱，双轨时仅可省略或传 0")
    route = sub.add_parser("configure", help="设置输出、左右通道和可选输入")
    route.add_argument("output_id")
    route.add_argument("left", type=int)
    route.add_argument("right", type=int)
    route.add_argument("--input-id")
    route.add_argument("--input-channel", type=int)
    lyrics = sub.add_parser("lyrics", help="读取、导入、对齐或校正指定歌曲的歌词")
    operations = lyrics.add_subparsers(dest="op", required=True)
    for op, description in [("get","读取歌词文档"),("save","导入本地文件或标准输入"),
                            ("align","对齐新原文或已存歌词"),("adjust","校正偏移或行起点")]:
        form = operations.add_parser(op, help=description)
        form.add_argument("id", help="曲库歌曲 ID")
        if op != "get":
            form.add_argument("--revision", help="指定所见版本，省略则在请求前读取当前版本")
        if op in ("save","align"):
            form.add_argument("file", nargs="?" if op=="align" else None,
                              help="歌词文件，- 为标准输入，align 省略文件时使用已存歌词")
            form.add_argument("--format", choices=("auto",*FORMATS))
            form.add_argument("--language", choices=LANGUAGES)
        if op == "adjust":
            form.add_argument("--offset", type=float, required=True, help="绝对偏移秒数，正值推迟")
            form.add_argument("--starts", type=float, nargs="+", help="未加偏移的所有行起点，单位秒")
    return p


def read_text(file):
    from lyrics.formats import MAX_BYTES, decode_bytes
    if file == "-":
        return decode_bytes(sys.stdin.buffer.read(MAX_BYTES+1))
    path = Path(file)
    if not path.is_file():
        raise ValueError("请提供本地歌词文件")
    with path.open("rb") as handle:
        return decode_bytes(handle.read(MAX_BYTES+1))


def prepare_command(client, args):
    path = args.pop("path")
    file, fmt, language = args.pop("lyrics"), args.pop("format"), args.pop("language")
    if file is not None:
        args["lyrics"] = dict(text=read_text(file), format=fmt or "auto", language=language or "auto")
    elif fmt or language:
        raise ValueError("请用 --lyrics 指定歌词文件或标准输入")
    return client.upload(path, args)


def lyrics_command(client, args):
    song = args.pop("id")
    if args["op"] == "get":
        return client.lyrics(song)
    if args["revision"] is None:
        args["revision"] = client.lyrics(song)["revision"]
    file = args.pop("file", None)
    if file is not None:
        args.update(text=read_text(file), format=args.get("format") or "auto",
                    language=args.get("language") or "auto")
    return client.lyrics(song, {name:value for name,value in args.items() if value is not None})


def main(argv=None, root=ROOT):
    args = vars(parser().parse_args(argv))
    port, command = args.pop("port"), args.pop("command")
    try:
        if port is not None and (not 0 <= port <= 65535 or (port == 0 and command not in ("serve","start"))):
            raise ValueError("请输入有效的本地端口")
        if command == "serve":
            serve(root, PORT if port is None else port, no_tray=args["no_tray"])
            return 0
        if command == "start":
            result = start_source(root, port, **args)
        elif command == "stop":
            result = stop_source(root, port)
        else:
            if port is None:
                record = live_server(root)
                port = record["port"] if record else PORT
            client = Client(port)
            if command == "mcp":
                from .mcp import stdio
                stdio(client)
                return 0
            if command == "state":
                result = client.state()
            elif command == "devices":
                result = client.devices()
            elif command == "import":
                result = client.upload(args["path"])
            elif command == "prepare":
                result = prepare_command(client, args)
            elif command == "export":
                result = client.export(args.pop("id"), args)
            elif command == "download":
                result = client.download(args["token"], args["path"])
            elif command == "lyrics":
                result = lyrics_command(client, args)
            else:
                if command == "mix" and args["backing"] is None:
                    del args["backing"]
                result = client.action({"action": command, **args})
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, RuntimeError, ValueError, ImportError) as exc:
        print(f"操作失败，{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
