"""Compile the installed web UI into a standalone v1 shell, on each export."""
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
import stat


MARKER = b"<!--MC_SONG_DATA-->"
SHELL_LIMIT = 8 * 1024**2
_SLOT = MARKER.decode("ascii")
_CSS = ("player.css", "lyrics.css", "transfer.css")
_COMMON = ("melody.js", "lyrics.js", "transfer.js", "app.js")
_OFFLINE = ("routing.js", "offline.js")
_OUTPUT = """<div class="routing">
    <div class="route" id="output">
      <svg class="icon"><use href="#i-out"/></svg>
      <div class="route-info"><strong id="outName">系统默认输出</strong><small id="outChannels">立体声 · 48 kHz</small></div>
      <label for="outputVolume">音量</label>
      <input id="outputVolume" type="range" min="0" max="100" value="100" step="1">
      <output id="outputVolumeValue" for="outputVolume">100%</output>
      <div class="levels"><div><span>L</span><i id="levelL"></i></div><div><span>R</span><i id="levelR"></i></div></div>
    </div>
  </div>"""
_OUTPUT_STYLE = """
.offline #output { max-width:510px }
.offline #output .route-info { flex:none }
.offline #output label { color:var(--soft); font-size:12px }
.offline #outputVolume { min-width:0; margin:0; --value:100% }
.offline #outputVolumeValue { width:4ch; text-align:right; font:12px var(--mono); color:var(--soft) }
.offline #output .levels { width:28% }
@media (max-width:760px) {
  .offline #output { grid-column:1/-1; max-width:none; margin-right:0 }
}
@media (max-width:420px) {
  .offline #output label { position:absolute; clip-path:inset(100%); width:1px; height:1px }
  .offline #output .levels { width:24% }
}
"""
_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; media-src blob:; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; connect-src 'none'; frame-src 'none'; worker-src 'none'"
)
_POLICY = '<meta http-equiv="Content-Security-Policy" content="' + _CSP + '">'
_REMOTE = re.compile(r"""(?:\b(?:https?|wss?|ftp|file):/{2}|["'`]\s*//)""", re.I)
_CSS_LOAD = re.compile(r"@import\b|\b(?:url|image-set)\s*\(", re.I)
_BANNED_TAGS = {
    "base", "iframe", "frame", "frameset", "object", "embed", "applet", "style",
    "template", "noscript", "plaintext", "xmp", "foreignobject", "animate", "set",
}
_URL_ATTRS = {
    "src", "srcset", "srcdoc", "href", "xlink:href", "data", "action", "formaction",
    "poster", "ping", "background", "manifest", "http-equiv", "codebase", "archive",
}


def _check(condition):
    if not condition:
        raise ValueError("离线播放器资源或页面插槽无效，请检查本地安装")


def _check_inline(name, value):
    if name in _CSS:
        _check(not _CSS_LOAD.search(value) and not _REMOTE.search(value)
               and not re.search(r"</style", value, re.I))
    if name in (*_COMMON, *_OFFLINE):
        _check(not _REMOTE.search(value) and not re.search(r"</script|<!--", value, re.I))


def _standalone(files):
    """Specialize the validated shared controls, never the embedded song data."""
    files["player.css"] += _OUTPUT_STYLE
    # The desktop-only dialog is absent. Keep the editor and keyboard guards
    # for the remaining dialogs, and remove the native-only calls at export.
    for name in ("app.js", "transfer.js"):
        files[name] = (files[name].replace('!$("settings").open && ', '')
                       .replace('$("settings").open || ', '').replace(' || $("settings").open', ''))
    files["lyrics.js"] = (files["lyrics.js"].replace(" || state.saved_route?.output_id", "")
                          .replace("请先在音频设置中选择输出", "音频输出暂不可用"))
    files["transfer.js"] = (files["transfer.js"].replace("暂时无法连接本地播放器。", "演唱文件只读。")
                            .replace("请在当前任务完成并连接播放器后导入。", "演唱文件不支持导入。"))
    js = files["app.js"].replace("\r\n", "\n")

    def replace_span(start, stop, replacement=""):
        # These are unique source boundaries in the installed app, not patterns
        # from a song. Reject a changed contract rather than ship partial JS.
        nonlocal js
        _check(js.count(start) == js.count(stop) == 1 and js.index(start) < js.index(stop))
        js = js[:js.index(start)] + replacement + js[js.index(stop):]

    replace_span("const isOffline =", "let offlineRouteError =", "const isOffline = true;\n")
    replace_span("  let res;\n", "let queuedMix = null;", "}\n\n")
    replace_span('      if (data?.action==="configure")', 'errorMessage(err.message);\n      return false;',
                 "      ")
    replace_span('  $("play").title = !isOffline', 'playLabel+"（空格）";', '  $("play").title = ')
    replace_span("// Device discovery is deliberately separate", "// A missing melody is an explicit",
                 """function renderRouting() {
  if (offlineRouteError) return;
  try { offlinePlayer.renderRouting(state.player.peaks); }
  catch { unavailableRoute(); }
}

""")
    replace_span('  if (!isOffline && !state.player.playing', '  enable("play",false);')
    replace_span('  setText("scanHint",', '  $("repeat").onclick =')
    js = (js.replace("本地播放器连接中断，正在重试…", "正在读取演唱文件…")
          .replace('  if (!isOffline) enable("audio",online);\n', '')
          .replace('  enable("audio",false);\n', '').replace("音频设置不可用", "音频输出不可用")
          .replace("if (isOffline) bindOffline();\nelse bindNativeAudio();", "bindOffline();"))
    _check(not any(token in js for token in ('$("settings")', '"audio"', "bindNativeAudio",
                                            "saved_route", "/api/devices", "fetch(")))
    files["app.js"] = js
    for name in ("player.css", "lyrics.js", "transfer.js", "app.js"):
        _check_inline(name, files[name])


def _read_assets():
    # Do not use an HTML URL, current working directory or user field as a path.
    root = Path(__file__).resolve(strict=True).parent.parent
    web = root / "web"
    dedicated = root / "app" / "share_assets"
    remaining = SHELL_LIMIT
    files = {}
    for directory in (web, dedicated):
        info = directory.lstat()
        _check(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0)
               & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    for directory, names in ((web, ("index.html", *_CSS, *_COMMON)),
                             (dedicated, ("player.html", *_OFFLINE))):
        for name in names:
            path = directory / name
            info = path.lstat()
            _check(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= remaining
                   and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                   and path.resolve(strict=True) == path)
            with path.open("rb") as handle:
                raw = handle.read(remaining + 1)
            _check(len(raw) == info.st_size)
            remaining -= len(raw)
            value = raw.decode("utf-8-sig")
            _check(value.strip() and "\x00" not in value)
            if name == "player.html":
                _check(value.strip() == _SLOT)
            else:
                _check(_SLOT not in value)
            _check_inline(name, value)
            files[name] = value
    _standalone(files)
    return files


class _Page(HTMLParser):
    """Locate real tags and patch their source spans, leaving shared markup intact."""

    def __init__(self, files):
        super().__init__(convert_charrefs=False)
        self.files = files
        self.source = files["index.html"]
        self.offsets = [0] + [m.end() for m in re.finditer("\n", self.source)]
        self.edits = []
        self.phase = "start"
        self.styles = []
        self.scripts = []
        self.pending = None
        self.guides = set()
        self.regions = set()
        self.region = None

    def _pos(self):
        line, col = self.getpos()
        return self.offsets[line-1] + col

    def handle_decl(self, decl):
        _check(self.phase == "start" and decl.lower() == "doctype html")

    def handle_startendtag(self, tag, attrs):
        _check(tag not in {"html", "head", "body", "script", "div", "dialog"})
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        _check(len(attrs) == len(pairs) and tag not in _BANNED_TAGS)
        start = self._pos()
        end = start + len(self.get_starttag_text())
        for name, value in pairs:
            _check(not name.startswith("on") and not name.startswith("xmlns:"))
            if name == "id":
                _check(not (value or "").lower().startswith("mc-"))
            if name == "xmlns":
                _check(tag == "svg" and value == "http://www.w3.org/2000/svg")
            if name in _URL_ATTRS and tag not in ("link", "script"):
                _check(tag == "use" and name in ("href", "xlink:href")
                       and re.fullmatch(r"#[\w.-]+", value or ""))
            if name == "style" or name in ("fill", "stroke", "filter", "mask", "clip-path"):
                _check(not _CSS_LOAD.search(value or "") and not _REMOTE.search(value or ""))
        if tag == "html":
            _check(self.phase == "start")
            classes = (attrs.get("class") or "").split()
            _check("offline" not in classes)
            attrs["class"] = " ".join([*classes, "offline"])
            root = "<html" + "".join(
                f' {k}="{escape(v or "", quote=True)}"' for k,v in attrs.items()) + ">"
            self.edits.append((start, end, root))
            self.phase = "html"
        elif tag == "head":
            _check(self.phase == "html")
            self.edits.append((end, end, "\n  " + _POLICY))
            self.phase = "head"
        elif tag == "body":
            _check(self.phase == "after-head")
            self.phase = "body"
        elif tag == "link":
            _check(self.phase == "head" and set(attrs) == {"rel", "href"})
            if attrs["rel"] == "icon":
                _check(attrs["href"] == "data:,")
                return
            if attrs["href"] == "/guide.css":
                _check(attrs["rel"] == "stylesheet" and "css" not in self.guides)
                self.guides.add("css")
                self.edits.append((start, end, ""))
                return
            _check(attrs["rel"] == "stylesheet" and len(self.styles) < len(_CSS))
            name = _CSS[len(self.styles)]
            _check(attrs["href"] in ("/"+name, name))
            self.styles.append(name)
            self.edits.append((start, end, "<style>\n" + self.files[name] + "\n</style>"))
        elif tag == "script":
            _check(self.phase == "head" and self.pending is None and set(attrs) <= {"defer", "src"})
            self.pending = (start, end)
            if attrs.get("src") == "/guide.js":
                _check(attrs == {"defer": None, "src": "/guide.js"} and "js" not in self.guides)
                self.guides.add("js")
                return
            _check(len(self.scripts) < len(_COMMON))
            name = _COMMON[len(self.scripts)]
            _check(attrs.get("src") in ("/"+name, name))
            self.scripts.append(name)
        else:
            _check(self.phase == "body" or (self.phase == "head" and tag in ("title", "meta")))
            # Still validate every nested tag and attribute before replacing
            # the native routing bar and removing the audio setup dialog.
            if ((tag == "div" and attrs.get("class") == "routing") or
                    (tag == "dialog" and attrs.get("id") == "settings")):
                _check(self.region is None and tag not in self.regions)
                self.regions.add(tag)
                self.region = tag
                self.region_start = start
                self.depth = 1
            elif self.region == tag:
                self.depth += 1

    def handle_endtag(self, tag):
        if self.region == tag:
            self.depth -= 1
            if not self.depth:
                end = self.source.index(">", self._pos()) + 1
                self.edits.append((self.region_start, end, _OUTPUT if tag == "div" else ""))
                self.region = None
        elif tag == "script":
            _check(self.pending is not None)
            start, content = self.pending
            close = self._pos()
            _check(not self.source[content:close].strip())
            self.edits.append((start, self.source.index(">", close)+1, ""))
            self.pending = None
        elif tag == "head":
            _check(self.phase == "head" and tuple(self.styles) == _CSS and tuple(self.scripts) == _COMMON)
            _check(not self.guides or self.guides == {"css", "js"})
            self.phase = "after-head"
        elif tag == "body":
            _check(self.phase == "body" and self.region is None and self.regions == {"div", "dialog"})
            scripts = "".join("<script>\n" + self.files[name] + "\n</script>\n"
                              for name in (*_OFFLINE, *_COMMON))
            pos = self._pos()
            self.edits.append((pos, pos, "\n" + _SLOT + "\n" + scripts))
            self.phase = "after-body"
        elif tag == "html":
            _check(self.phase == "after-body")
            self.phase = "done"

    def render(self):
        self.feed(self.source)
        self.close()
        _check(self.phase == "done" and self.pending is None)
        parts = []
        cursor = 0
        for start, end, replacement in self.edits:
            _check(cursor <= start <= end)
            parts.extend((self.source[cursor:start], replacement))
            cursor = end
        parts.append(self.source[cursor:])
        shell = "".join(parts).encode("utf8")
        _check(len(shell) <= SHELL_LIMIT-2 and shell.count(MARKER) == 1)
        return shell


def build_shell() -> bytes:
    """Read only installed assets. No cache, subprocess, service or network."""
    try:
        return _Page(_read_assets()).render()
    except (OSError, UnicodeError, AssertionError) as exc:
        raise ValueError("本地离线播放器资源缺失或格式错误，请检查安装") from exc
