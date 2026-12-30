"""Minimal newline-delimited MCP stdio transport for an already running server."""
import json
import sys

from . import __version__
from .controller import FIELDS
from .lyrics_store import FORMATS, LANGUAGES, MAX_LINES, MAX_TEXT

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
EMPTY = dict(type="object", properties={}, additionalProperties=False)
GAIN = dict(type="number", minimum=0, maximum=1)
CHANNEL = dict(type="integer", minimum=1)
TOOLS = [
    dict(name="state", description="读取本地曲库、任务和播放状态，无需打开音频设备。",
         inputSchema=EMPTY, annotations=dict(readOnlyHint=True)),
    dict(name="devices", description="仅在用户明确要求刷新音频设备时调用，可能初始化 ASIO 驱动。",
         inputSchema=EMPTY),
    dict(name="lyrics",
         description=("仅在用户明确要求时处理其提供的原文。get 读取指定歌曲的本地歌词。"
                      "写操作须携带最新 revision，未保存过歌词时传空字符串。"
                      "save 导入 text、format 和 language。align 提交同样的原文或省略 text 使用已保存歌词。"
                      "adjust 传绝对偏移秒数 offset，可附所有行未叠加偏移的起点 starts。"
                      "不能传文件路径、网址或自行生成原文。"),
         inputSchema=dict(type="object",required=["id","op"],additionalProperties=False,
            properties=dict(id=dict(type="string"), op=dict(type="string",enum=["get","save","align","adjust"]),
                            revision=dict(type="string"),text=dict(type="string",maxLength=MAX_TEXT),
                            format=dict(type="string",enum=["auto",*FORMATS]),
                            language=dict(type="string",enum=list(LANGUAGES)),
                            offset=dict(type="number"), starts=dict(type="array",maxItems=MAX_LINES,
                                                                 items=dict(type="number",minimum=0))))),
    dict(name="export",
         description=("应用户要求在本地生成单曲演唱 HTML，可从 state.export 读取附件地址。"
                      "传曲库 id、非空调号列表 keys 和可选 codec，默认 opus。"
                      "普通歌曲会先制作缺失调号，演唱文件仅支持已有调号。仅生成，不对外发送。"),
         inputSchema=dict(type="object",required=["id","keys"],additionalProperties=False,
            properties=dict(id=dict(type="string"),codec=dict(type="string",enum=["opus","flac"]),
                            keys=dict(type="array",minItems=1,maxItems=13,uniqueItems=True,
                                      items=dict(type="integer",minimum=-6,maximum=6))))),
    dict(name="action",
         description=("控制当前本地播放器。select 传 id，seek 传秒数 seconds，mix 传 inst 和 vocals，"
             "三轨时 vocals 代表主唱，backing 代表和声，省略则跟随主唱。双轨时 backing 只能省略或传 0。"
             "configure 传 output_id、left、right 以及可选的 input_id 和 input_channel，编号从 1 开始。"
             "pitch 传整数 semitones，separate、harmony、melody、play、pause 无其他参数。"
             "仅在 Kim 分离成功后按需调用 harmony 分离主唱和和声。"
             "仅在用户明确要求时播放、配置或发起后台处理。"),
         inputSchema=dict(type="object", required=["action"], additionalProperties=False,
            properties=dict(action=dict(type="string", enum=list(FIELDS)), id=dict(type="string"),
                seconds=dict(type="number", minimum=0), inst=GAIN, vocals=GAIN, backing=GAIN,
                output_id=dict(type="string"),
                left=CHANNEL, right=CHANNEL, input_id=dict(type=["string", "null"]),
                input_channel=dict(type=["integer", "null"], minimum=1),
                semitones=dict(type="integer", minimum=-6, maximum=6)))),
]


def _error(id_, code, message):
    return dict(jsonrpc="2.0", id=id_, error=dict(code=code, message=message))


def dispatch(client, message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(None, -32600, "JSON-RPC 请求无效")
    if "id" not in message:
        return None
    id_, method, params = message["id"], message["method"], message.get("params", {})
    if not isinstance(params, dict):
        return _error(id_, -32602, "params 必须是对象")
    if method == "initialize":
        version = params.get("protocolVersion")
        result = dict(protocolVersion=version if version in VERSIONS else VERSIONS[0],
                      capabilities=dict(tools=dict(listChanged=False)),
                      serverInfo=dict(name="chunchong-mingchang", version=__version__))
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments", {})
        if (name not in ("state", "devices", "action", "lyrics", "export") or not isinstance(args, dict)
                or (name in ("state","devices") and args)):
            return _error(id_, -32602, "未知工具或工具参数有误")
        try:
            if name == "action":
                data = client.action(args)
            elif name == "export":
                payload = dict(args)
                data = client.export(payload.pop("id", None), payload)
            elif name == "lyrics":
                payload = dict(args)
                song = payload.pop("id", None)
                if payload.get("op") == "get":
                    if len(payload) != 1:
                        raise ValueError("读取歌词只需要歌曲 ID 和 op")
                    data = client.lyrics(song)
                else:
                    data = client.lyrics(song, payload)
            elif name == "devices":
                data = client.devices()
            else:
                data = client.state()
            result = dict(content=[dict(type="text", text=json.dumps(data, ensure_ascii=False))], isError=False)
        except (RuntimeError, ValueError) as exc:
            result = dict(content=[dict(type="text", text=str(exc))], isError=True)
    else:
        return _error(id_, -32601, "不支持的方法")
    return dict(jsonrpc="2.0", id=id_, result=result)


def stdio(client):
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        try:
            response = dispatch(client, json.loads(line.decode("utf-8")))
        except (ValueError, RecursionError, OverflowError):
            response = _error(None, -32700, "请发送单行 UTF-8 JSON")
        if response is not None:
            sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
