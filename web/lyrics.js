"use strict";

// Read only the selected song. The server owns timing, text and revision.
// All drawing, including the timing editor, uses the melody's transport clock.
class LyricsView {
  constructor() {
    this.pending = new Map();
    this.rows = [];
    this.timeline = [];
    this.following = true;
    this.editor = null;
    this.dialog = $("lyricsDialog");
    this.list = $("lyricLines");
    $("lyricsHide").onclick = () => this.collapse(true);
    $("lyricsShow").onclick = () => this.collapse(false);
    $("lyricRetry").onclick = () => this.load();
    $("lyricEdit").onclick = $("lyricStart").onclick = $("lyricAlign").onclick = () => this.open();
    $("lyricTiming").onclick = () => this.open(true);
    $("lyricFollow").onclick = () => this.follow(true);
    this.list.onwheel = this.list.ontouchmove = () => this.follow(false);
    this.list.onpointerdown = e => { if (e.target===this.list) this.follow(false); };
    this.list.onkeydown = e => {
      if (["ArrowUp","ArrowDown","PageUp","PageDown","Home","End","Tab"].includes(e.key)) this.follow(false);
    };
    this.resize = new ResizeObserver(() => this.center());
    this.resize.observe(this.list);
    if (!isOffline) this.bindEditor();
  }
  collapse(hide) {
    show("lyricsPanel",!hide);
    show("lyricsShow",hide);
    $("practice").classList.toggle("collapsed",hide);
    if (!hide) this.center();
  }
  follow(on) {
    this.following = on;
    show("lyricFollow",!on && !!this.timeline.length);
    if (on) this.center();
  }
  center() {
    if (!this.following || $("lyricsPanel").hidden) return;
    const row = this.rows[this.active] || this.rows[this.next] || this.rows.at(-1);
    if (row && this.timeline.length) {
      // Scroll the lyrics only. scrollIntoView would move the whole page on mobile.
      this.list.scrollTop = Math.max(0,row.offsetTop - Math.max(0,(this.list.clientHeight-row.offsetHeight)*.38));
    }
  }
  get locked() {
    return !!(state?.job && !state.job.error && state.job.song===this.id && /对齐/.test(state.job.task));
  }
  sync() {
    const id = song?.id || null, version = song?.lyrics_revision ?? "";
    const change = this.id!==id;
    if (change || this.version!==version || this.exists!==song?.lyrics) {
      if (change) {
        this.close();
        this.queuedFile = null;
      }
      this.id = id;
      this.version = version;
      this.exists = song?.lyrics;
      this.load();
    }
    this.controls();
  }
  async load(reopen=false) {
    this.reader?.abort();
    const reader = this.reader = new AbortController();
    const id = this.id;
    this.error = "";
    this.doc = null;
    this.build();
    if (!id) return;
    this.controls();
    try {
      const data = isOffline && this.exists===false ? {lines:[],revision:""} :
        await request(songURL(id,"lyrics"),{signal:reader.signal});
      if (reader.signal.aborted) return;
      if (!Array.isArray(data?.lines) || (!isOffline && typeof data.revision!=="string")) throw new Error("无法读取歌词版本");
      this.doc = isOffline ? {offset:0,revision:"",...data} : data;
      if (this.pending.get(id)?.revision!==data.revision) this.pending.delete(id);
      this.build();
    } catch (err) {
      if (reader.signal.aborted) return;
      this.error = err.message;
    }
    this.controls();
    this.tick(position());
    if (this.queuedFile && this.doc) {
      const file = this.queuedFile;
      this.queuedFile = null;
      this.drop([file]);
    } else if (reopen && this.doc && !this.editor) this.open();
  }
  controls() {
    const ready = this.doc && usable(), lines = !!this.rows.length;
    const canEdit = !isOffline && ready && !this.locked;
    show("lyricEmpty",!lines);
    show("lyricInfo",lines);
    show("lyricLines",lines);
    show("lyricStart",!isOffline && !!this.doc && !lines);
    show("lyricTypes",!isOffline && !!this.doc && !lines && !this.locked);
    show("lyricTiming",!isOffline && this.timeline.length>0);
    show("lyricRetry",!!this.error);
    enable("lyricRetry",usable());
    const retry = this.pending.has(this.id) && !this.locked;
    setText("lyricReason",!this.id ? isOffline ? "暂无可显示的歌词" : "选择歌曲后查看歌词" : this.error ||
      (!this.doc ? "正在读取歌词…" : this.locked ? "正在本地对齐…" :
        isOffline ? "这份演唱文件未附带歌词" : retry ? "上次对齐未完成，可重新尝试" : "添加歌词，跟随原唱练习"));
    for (const id of ["lyricEdit","lyricAlign","lyricStart","lyricTiming"]) enable(id,canEdit);
    show("lyricAlign",!isOffline && !song?.shared);
    setText("lyricAlign",this.locked ? "对齐中…" : retry ? "重试对齐" : "本地对齐");
    $("lyricAlign").title = "导入或粘贴原文，在本机自动对齐";
    if (this.editor) this.editorControls();
  }
  static warning(doc) {
    const text = doc?.warning || "";
    if (doc?.method==="acoustic" && !/估时|估算|(?:保留|沿用)[^。]*(?:时间|时标)/.test(text)) {
      return "当前使用估时或保留的旧时间。"+text;
    }
    return text;
  }
  build() {
    this.rows = [];
    this.timeline = [];
    this.active = this.next = -1;
    const frag = document.createDocumentFragment();
    const doc = this.doc;
    for (const [index,line] of (doc?.lines || []).entries()) {
      const timed = Number.isFinite(line.start);
      const row = document.createElement(timed ? "button" : "p");
      row.textContent = line.text;
      row.setAttribute("dir","auto");
      row.classList.toggle("review",!!line.review);
      if (timed) {
        const start = line.start + doc.offset;
        this.timeline.push({index,start,end:Number.isFinite(line.end) ? line.end+doc.offset : null});
        row.title = "跳到 "+clock(start)+(line.review ? " · 建议校时" : "");
        row.onclick = () => {
          if (this.doc!==doc || !usable()) return;
          this.follow(true);
          seek(start);
        };
      }
      this.rows.push(row);
      frag.append(row);
    }
    this.timeline.sort((a,b)=>a.start-b.start);
    this.list.replaceChildren(frag);
    this.list.scrollTop = 0;
    this.following = true;
    show("lyricFollow",false);
    setText("lyricPhase",this.rows.length ? isOffline || song?.shared ? "未定时" : "未定时 · 可本地对齐" : "");
    // Give the warning a separate line so timing and follow controls keep their width.
    const phase = $("lyricPhase"), estimated = doc?.method==="acoustic";
    phase.title = LyricsView.warning(doc);
    phase.style.whiteSpace = estimated ? "pre-line" : "";
    phase.style.lineHeight = estimated ? "1.2" : "";
    phase.style.color = estimated ? "var(--peach)" : "";
    $("lyricInfo").style.paddingBlock = estimated ? "4px" : "";
  }
  tick(t) {
    if (this.editor?.timing) this.preview(t);
    if (!this.timeline.length) return;
    const stamps = this.timeline;
    let lo = 0, hi = stamps.length;
    while (lo<hi) {
      const m = (lo+hi)>>>1;
      if (stamps[m].start<=t+1e-7) lo = m+1;
      else hi = m;
    }
    const prev = stamps[lo-1], next = stamps[lo];
    // Carry the sung line over a breath. Never flash a one-second countdown between phrases.
    const breath = 1.5;
    const hold = prev && next && next.start-(prev.end ?? next.start)<breath;
    const current = prev && (hold || t<(prev.end ?? next?.start ?? duration())) ? prev.index : -1;
    const future = next?.index ?? -1;
    if (current!==this.active || future!==this.next) {
      this.rows[this.active]?.removeAttribute("aria-current");
      this.rows[this.next]?.classList.toggle("next",false);
      this.rows[current]?.setAttribute("aria-current","true");
      this.rows[future]?.classList.toggle("next",true);
      this.active = current;
      this.next = future;
      this.center();
    }
    const status = current>=0 ? (current+1)+" / "+this.rows.length+(this.doc.lines[current].review?" · 待校时":"") :
      !next ? "尾奏" : !prev && next.start<breath ? "即将开始" :
      (prev?"间奏":"前奏")+" · "+Math.ceil(next.start-t)+" 秒后";
    setText("lyricPhase",this.doc.method==="acoustic" ? "未可靠匹配\n"+status : status);
  }

  static accepts(file) { return /\.(lrc|srt|vtt|txt)$/i.test(file.name); }
  static tooLong(text) {
    // Count Unicode code points like the local service, not UTF-16 code units.
    if (text.length<=200000) return false;
    let count = 0;
    for (const _ of text) if (++count>200000) return true;
    return false;
  }
  static decode(bytes) {
    const data = new Uint8Array(bytes);
    const as = name => new TextDecoder(name,{fatal:true}).decode(data);
    let value;
    if (data[0]===255 && data[1]===254) value = as("utf-16le");
    else if (data[0]===254 && data[1]===255) value = as("utf-16be");
    else {
      try { value = as("utf-8"); }
      catch { value = as("gb18030"); }
    }
    if (value.includes("\0")) throw new Error();
    return value;
  }
  async drop(files) {
    if (isOffline) return;
    const report = msg => this.editor ? this.message(msg) : errorMessage(msg);
    if (files.length!==1 || !LyricsView.accepts(files[0])) return report("请单独拖入一个 LRC、SRT、VTT 或 TXT 文件。");
    if (!usable()) return report("请先选择要导入歌词的歌曲。");
    if (this.locked) return report("这首歌正在对齐，请稍后再导入。");
    const file = files[0];
    if (file.size>3*1024*1024) return report("文件超过 3 MiB，请选择较小的歌词文件。");
    if (!this.doc) {
      if (!this.error) this.queuedFile = file;
      else report("请先重新读取当前歌词。");
      return;
    }
    if (!this.editor) this.open();
    const editor = this.editor;
    if (!editor || editor.saving) return;
    this.page(false);
    const token = editor.reading = {};
    this.editorControls();
    this.message("正在读取本地文件…");
    try {
      const text = LyricsView.decode(await file.arrayBuffer());
      if (this.editor!==editor || token!==editor.reading) return;
      if (!text.trim()) return this.message("文件为空，请选择其他文件。");
      if (LyricsView.tooLong(text)) return this.message("文件超过 20 万字符，未替换现有原文。");
      this.source(text,"auto");
      this.message("文件已读入，确认后再保存或对齐。");
    } catch {
      if (this.editor===editor && token===editor.reading) this.message("无法读取文本，请检查文件或改用 UTF-8、GB18030。");
    } finally {
      if (this.editor===editor && token===editor.reading) {
        editor.reading = null;
        this.editorControls();
      }
    }
  }

  bindEditor() {
    $("lyricClose").onclick = () => this.close();
    this.dialog.oncancel = e => { e.preventDefault(); this.close(); };
    $("lyricPick").onclick = () => $("lyricFile").click();
    $("lyricFile").onchange = e => {
      if (e.target.files.length) this.drop([...e.target.files]);
      e.target.value = "";
    };
    $("lyricText").oninput = e => {
      if (e.inputType==="insertFromPaste") $("lyricFormat").value = "auto";
      this.editor.tooLong = LyricsView.tooLong(this.sourceText());
      this.message(this.editor.tooLong ? "歌词超过 20 万字符，请缩短后再保存或对齐。" : "");
      this.editorControls();
    };
    $("lyricReload").onclick = () => {
      if (!this.editor || this.editor.saving) return;
      this.pending.delete(this.id);
      this.close();
      this.load(true);
    };
    $("textTab").onclick = () => this.page(false);
    $("timingTab").onclick = () => this.page(true);
    $("lyricSave").onclick = () => this.commit("save");
    $("lyricSubmit").onclick = () => this.commit("align");
    $("lyricAdjust").onclick = () => this.commit("adjust");
    for (const [id,step] of [["earlier",-.1],["later",.1],["zeroOffset",0]]) {
      $(id).onclick = () => {
        $("lyricOffset").value = step ? Number(((this.offset() || 0)+step).toFixed(6)) : 0;
        this.lineInfo();
      };
    }
    $("lyricOffset").oninput = $("lyricLine").onchange = () => this.lineInfo();
    $("lyricMark").onclick = () => this.mark();
    $("lyricSeek").onclick = () => {
      if (Number.isFinite(this.offset())) seek(this.editor.starts[this.line()]+this.offset());
    };
    $("lyricPlay").onclick = () => $("play").click();
    $("lyricCursor").oninput = e => {
      this.editor.dragging = Number(e.target.value);
      this.preview(position());
    };
    $("lyricCursor").onpointercancel = () => {
      this.editor.dragging = null;
      this.preview(position());
    };
    $("lyricCursor").onchange = e => {
      this.editor.dragging = null;
      seek(Number(e.target.value));
    };
  }
  message(text) { setText("lyricMessage",text); }
  source(text,format) {
    $("lyricText").value = text;
    // Native textarea values normalize CRLF. Keep the imported source intact until edited.
    this.editor.raw = text;
    this.editor.tooLong = LyricsView.tooLong(text);
    this.editor.initial = $("lyricText").value;
    $("lyricFormat").value = format;
  }
  sourceText() {
    const value = $("lyricText").value;
    return value===this.editor.initial ? this.editor.raw : value;
  }
  open(timing=false) {
    if (isOffline || !this.doc || !usable() || this.locked || this.editor) return;
    finishMix();
    closePitch();
    this.collapse(false);
    const doc = this.doc;
    const retry = !timing && this.pending.get(this.id);
    const starts = doc.lines.map(line=>line.start);
    show("saveCaution",starts.some(Number.isFinite));
    this.editor = {id:this.id,doc,starts,timing:false,dragging:null};
    setText("editorSong",song.title);
    setText("alignmentHint",song.shared ? "演唱文件仅使用已有时标。可导入带时间的歌词或手动校时。" :
      "本地对齐会在本机按原唱自动校准每句时间，保留原词。");
    setText("lyricMethod",!doc.lines.length ? "" :
      ({plain:"未定时",source:"原始时标",neural:"原唱匹配",acoustic:"未可靠匹配",manual:"已校时"})[doc.method] || "");
    const review = doc.lines.filter(line=>line.review).length;
    const note = LyricsView.warning(doc);
    const counted = note.match(/\d+(?=\s*[行句])/g)?.includes(String(review));
    const warning = [note, review && !counted && review+" 句建议核对起点"].filter(Boolean).join(" · ");
    setText("lyricWarning",warning);
    show("lyricWarning",!!warning);
    this.source(retry ? retry.text : doc.text, retry ? retry.format : doc.text ? doc.format : "auto");
    $("lyricLanguage").value = retry ? retry.language : doc.language;
    $("lyricOffset").value = doc.offset;
    $("lyricCursor").max = duration();
    $("lyricLine").replaceChildren();
    for (const [i,line] of doc.lines.entries()) {
      $("lyricLine").add(new Option((i+1)+(line.review ? " · 待校时":"")+"　"+line.text,i));
    }
    $("lyricLine").value = this.active>=0 ? this.active : this.next>=0 ? this.next : Math.max(0,starts.length-1);
    this.page(timing);
    if (retry) this.message("上次提交的原文已保留，可检查后重试本地对齐。");
    this.dialog.showModal();
    if (!timing && !doc.text) $("lyricText").focus();
  }
  close() {
    if (!this.editor) return;
    this.editor = null;
    this.dialog.close();
    $("lyricText").value = "";
    $("lyricLine").replaceChildren();
  }
  page(timing) {
    this.editor.timing = timing;
    for (const id of ["textPage","lyricSave"]) show(id,!timing);
    show("lyricSubmit",!timing && !song.shared);
    for (const id of ["timingPage","lyricAdjust"]) show(id,timing);
    pressed("textTab",!timing);
    pressed("timingTab",timing);
    this.message("");
    if (timing) {
      this.lineInfo();
      this.preview(position());
    }
    this.editorControls();
  }
  editorControls() {
    const e = this.editor;
    if (!e) return;
    const stale = e.conflict || e.doc.revision!==(this.doc?.revision ?? this.version);
    const waiting = !!(e.saving || e.reading);
    const ready = usable() && !stale && !waiting && !this.locked;
    const nonempty = !e.tooLong && !!$("lyricText").value.trim();
    const timed = e.starts.length && e.starts.every(Number.isFinite);
    enable("lyricSave",ready && nonempty);
    enable("lyricSubmit",ready && nonempty && !busy() && !song.shared);
    enable("lyricAdjust",ready && timed && Number.isFinite(this.offset()));
    enable("lyricReload",!waiting && usable() && !this.locked);
    show("lyricReload",!!stale && !e.saving);
    enable("timingTab",!waiting && timed && this.sourceText()===e.doc.text);
    $("timingTab").title = !timed ? "请先导入时间或完成本地对齐" : "调整已保存的歌词时间";
    enable("textTab",!waiting);
    for (const id of ["lyricPick","lyricFile","lyricText","lyricLanguage","lyricFormat","lyricOffset",
      "lyricLine","earlier","later","zeroOffset"]) enable(id,!waiting);
    enable("lyricMark",ready && timed && Number.isFinite(this.offset()));
    enable("lyricSeek",usable() && timed && Number.isFinite(this.offset()) && !waiting);
    enable("lyricCursor",usable() && !waiting);
    const canPlay = state.player.playing || state.player.output_id || state.saved_route?.output_id;
    enable("lyricPlay",usable() && canPlay && !waiting);
    setText("lyricPlay",state.player.playing ? "暂停" : "播放");
    $("lyricPlay").title = canPlay ? "播放或暂停当前歌曲" : "请先在音频设置中选择输出";
    setText("lyricSubmit",e.saving==="align" ? "正在提交…" : this.locked ? "对齐中…" :
      busy() ? "等待任务完成" : "本地对齐");
    if (!waiting && stale) this.message("歌词已在别处更新。请先复制要保留的修改，再重载已存内容。");
    else if (!waiting && this.locked) this.message("这首歌正在本地对齐，完成后再编辑。");
  }
  offset() {
    const value = $("lyricOffset").value;
    return value.trim() ? Number(value) : NaN;
  }
  line() { return Number($("lyricLine").value); }
  stamp(t) {
    const cs = Math.round(Math.abs(t)*100);
    return (t<0 ? "−" : "")+clock(cs/100)+"."+String(cs%100).padStart(2,"0");
  }
  lineInfo() {
    const value = this.offset()+this.editor.starts[this.line()];
    setText("lyricSeek",Number.isFinite(value) ? "跳至 "+this.stamp(value) : "起点 —");
    this.message(Number.isFinite(value) ? "" : "请输入有效的秒数。");
    this.editorControls();
  }
  preview(t) {
    const current = this.editor.dragging ?? t;
    setText("lyricClock",this.stamp(current));
    if (this.editor.dragging===null) $("lyricCursor").value = current;
    $("lyricCursor").style.setProperty("--value",(duration() ? current/duration()*100 : 0)+"%");
  }
  mark() {
    const starts = this.editor.starts, index = this.line();
    const target = Number((position()-this.offset()).toFixed(6));
    if (!Number.isFinite(target) || target<0 || target>=duration()) {
      return this.message("扣除整体偏移后，起点须在歌曲时长内。");
    }
    if (index>0 && target<=starts[index-1] || index+1<starts.length && target>=starts[index+1]) {
      return this.message("请保持时间顺序，起点应晚于上一句、早于下一句。");
    }
    starts[index] = target;
    this.lineInfo();
    this.message("已设置第 "+(index+1)+" 句起点，保存校时后生效。");
  }
  async commit(op) {
    if (op==="align" && song?.shared) return;
    const editor = this.editor;
    if (!editor || editor.reading || editor.saving || this.locked || !usable()) return;
    const {doc,starts,id} = editor;
    const payload = {op,revision:doc.revision};
    if (op==="adjust") {
      const offset = this.offset();
      if (!Number.isFinite(offset)) return this.message("请输入有效的偏移秒数。");
      payload.offset = offset;
      if (starts.some((v,i)=>v!==doc.lines[i].start)) payload.starts = [...starts];
    } else {
      const text = this.sourceText();
      if (!text.trim()) return this.message("请先导入或粘贴歌词。");
      Object.assign(payload,{text,format:$("lyricFormat").value,language:$("lyricLanguage").value});
    }
    editor.saving = op;
    this.editorControls();
    this.message(op==="align" ? "正在提交本地对齐…" : "正在保存…");
    try {
      const result = await writeLyrics(id,payload);
      if (op==="align" && result.job?.song===id) this.pending.set(id,payload);
      else this.pending.delete(id);
      if (this.editor===editor) this.close();
      this.controls();
    } catch (err) {
      if (this.editor!==editor) return;
      editor.saving = null;
      if (err.status===409 && !this.locked && !/正在|对齐中|任务|处理中/.test(err.message)) editor.conflict = true;
      this.editorControls();
      if (!editor.conflict) this.message(err.message);
    }
  }
}
