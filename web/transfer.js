"use strict";

// Native, local file inputs only. An imported HTML file is sent as opaque bytes.
class SongTransfer {
  static byteLimit = 2*1024**3;
  // Match audio.FORMATS and share_library.SUFFIXES, including on older page markup.
  static extensions = [".wav",".flac",".mp3",".opus",".ogg",".m4a",".mp4",".aac",".aif",".aiff",".ape",".wma",".html",".htm"];
  constructor() {
    $("files").accept = SongTransfer.extensions.join(",");
    this.sending = false;
    this.watch = null;
    for (const mode of ["import","export"]) {
      $(mode+"Close").onclick = $(mode+"Cancel").onclick = () => this.close();
      $(mode+"Dialog").oncancel = event => { event.preventDefault(); this.close(); };
      $(mode+"Confirm").onclick = () => this.confirm(mode);
    }
    $("export").onclick = () => this.openExport();
    $("downloadDismiss").onclick = () => show("downloadBar",false);
    for (const option of $("lyricLanguage").children) {
      $("prepareLanguage").add(new Option(option.text,option.value));
    }
    $("prepareClear").onclick = () => {
      this.raw = this.initial = $("prepareText").value = "";
      this.checkText();
      $("prepareText").focus();
    };
    $("prepareText").oninput = () => this.checkText();
    $("preparePick").onclick = () => $("prepareFile").click();
    $("prepareFile").onchange = e => {
      if (e.target.files.length) this.drop([...e.target.files]);
      e.target.value = "";
    };
    $("codecOpus").onclick = () => this.setCodec("opus");
    $("codecFlac").onclick = () => this.setCodec("flac");
    for (const id of ["prepareKeys","exportKeys"]) {
      for (let k=-6; k<=6; k++) {
        const chip = document.createElement("button");
        chip.textContent = keyLabel(k);
        chip.dataset.key = k;
        chip.onclick = () => {
          if (!this.open || this.sending || chip.disabled) return;
          if (this.keys.has(k)) this.keys.delete(k);
          else this.keys.add(k);
          this.chips();
        };
        $(id).append(chip);
      }
    }
  }
  get open() { return $("importDialog").open || $("exportDialog").open; }
  get canStart() { return online && !selecting && !importing && !this.sending && !busy(); }
  get selected() { return [...this.keys].sort((a,b)=>a-b); }
  get maxKeys() {
    // Decoded stereo float32 plus the per-track allowance in songfile_manifest.
    // The encoded HTML has a separate limit. A compression estimate cannot enforce it.
    const perTrack = Math.round(duration()*48000)*8+4096;
    const perKey = perTrack*(hasBacking() ? 3 : 2);
    return Math.min(13,Math.floor(SongTransfer.byteLimit/perKey));
  }
  static size(bytes) {
    const mb = bytes/1048576;
    if (mb>=1024) return (mb/1024).toFixed(1)+" GB";
    if (mb<1) return Math.max(1,Math.round(bytes/1024))+" KB";
    return mb.toFixed(mb>=100 ? 0 : 1)+" MB";
  }
  sync() {
    enable("import",this.canStart);
    enable("export",this.canStart && hasStems());
    setText("exportLabel",song?.shared ? "重新导出演唱文件" : "导出演唱文件");
    $("export").title = !song ? "请先选择歌曲" : !hasStems() ? "分离伴奏后可导出" :
      busy() ? "当前任务结束后可导出" : "生成可双击离线跟唱的单个 HTML 文件";
    // A synchronous response may already contain the finished file. Close the
    // modal before activating its download link, which lives outside the dialog.
    if (this.watch && !this.sending) this.checkDownload();
    if (!this.open) return;
    if (this.mode==="export" && song?.id!==this.target && !this.sending) {
      this.close();
      errorMessage("已切换歌曲，请重新选择要导出的调号。");
      return;
    }
    this.controls();
  }
  close() {
    if (this.sending || !this.mode) return;
    $(this.mode+"Dialog").close();
    this.mode = this.file = this.target = this.reading = this.keys = null;
    this.raw = this.initial = $("prepareText").value = "";
    this.issue = "";
  }
  controls() {
    const mode = this.mode;
    if (!mode) return;
    const exporting = mode==="export";
    const locked = this.sending;
    const max = exporting ? this.maxKeys : 0;
    const tooLarge = exporting && this.keys.size>max;
    const sizeIssue = !tooLarge ? "" : max ?
      "解码数据超过 2 GiB，本曲最多可选 "+max+" 个调号。请减少所选调号。" :
      "本曲单个调号的解码数据已超过 2 GiB，无法导出。";
    const issue = locked ? "" : !online ? "暂时无法连接本地播放器。" :
      busy() ? "请等待当前任务完成。"+(state.job?.task || "") : sizeIssue || this.issue;
    setText(mode+"Error",issue || "");
    for (const suffix of ["Close","Cancel"]) enable(mode+suffix,!locked);
    if (exporting) {
      enable("codecOpus",!locked);
      enable("codecFlac",!locked);
      enable("exportConfirm",this.canStart && hasStems() && this.keys.size>0 && !tooLarge);
      setText("exportConfirm",locked ? "正在提交…" : "开始导出");
    } else {
      for (const id of ["makeHarmony","makeMelody","preparePick","prepareFile","prepareClear",
        "prepareText","prepareLanguage"]) enable(id,!locked && !this.reading);
      enable("importConfirm",this.canStart && !this.reading && this.validText);
      setText("importConfirm",locked ? "正在导入…" : this.shared ? "导入演唱文件" : "开始分离");
    }
  }

  openImport(files) {
    if (!files.length || this.open || $("settings").open || $("lyricsDialog").open) return;
    if (!this.canStart) return errorMessage("请在当前任务完成并连接播放器后导入。");
    if (files.length!==1) return errorMessage("请一次导入一个音频或演唱 HTML 文件。");
    const file = files[0];
    const dot = file.name.lastIndexOf(".");
    const suffix = dot>0 ? file.name.slice(dot).toLowerCase() : "";
    if (!SongTransfer.extensions.includes(suffix)) {
      return errorMessage("不支持此文件格式。请选择 WAV、FLAC、MP3、MP4 等含音轨的文件，或春虫鸣唱导出的演唱 HTML。");
    }
    const shared = suffix===".html" || suffix===".htm";
    if (file.size===0) return errorMessage("文件为空，请重新选择。");
    if (shared && file.size>SongTransfer.byteLimit) return errorMessage("演唱文件超过 2 GiB，无法导入。");
    closePitch();
    this.file = file;
    this.mode = "import";
    this.shared = shared;
    this.keys = new Set([0]);
    this.issue = "";
    this.validText = true;
    this.raw = this.initial = $("prepareText").value = "";
    $("makeHarmony").checked = false;
    $("makeMelody").checked = true;
    $("prepareLanguage").value = "auto";
    show("audioOptions",!shared);
    show("sharedOptions",shared);
    setText("importTitle",shared ? "导入演唱文件" : "导入歌曲");
    setText("importName",file.name);
    $("importName").title = file.name;
    setText("importSize",file.size ? SongTransfer.size(file.size) : "");
    this.chips();
    $("importDialog").showModal();
  }
  source() {
    const text = $("prepareText").value;
    return text===this.initial ? this.raw : text;
  }
  checkText() {
    const text = this.source();
    this.issue = !text.trim() ? "" : LyricsView.tooLong(text) ? "歌词超过 20 万字符，请缩短或清空后再导入。" :
      text.includes("\0") ? "歌词包含无效字符，请检查或清空。" : "";
    this.validText = !this.issue;
    this.controls();
  }
  async drop(files) {
    if (!this.open || this.sending) return;
    if (this.mode!=="import" || this.shared || files.length!==1 || !LyricsView.accepts(files[0])) {
      this.issue = this.mode==="import" && !this.shared ? "请拖入一个 LRC、SRT、VTT 或 TXT 歌词文件。" :
        "如需更换文件，请先关闭当前窗口。";
      this.controls();
      return;
    }
    const file = files[0], token = this.reading = {};
    this.issue = "正在读取歌词…";
    this.validText = false;
    this.controls();
    try {
      if (file.size>3*1024**2) { this.issue = "歌词文件超过 3 MiB，请重选或清空。"; return; }
      const text = LyricsView.decode(await file.arrayBuffer());
      if (token!==this.reading) return;
      if (!text.trim()) { this.issue = "歌词文件为空，请重选或清空。"; return; }
      if (LyricsView.tooLong(text)) { this.issue = "歌词超过 20 万字符，请重选或清空。"; return; }
      this.raw = text;
      $("prepareText").value = text;
      this.initial = $("prepareText").value;
      this.checkText();
    } catch {
      if (token===this.reading) this.issue = "无法读取歌词，请改用 UTF-8、GB18030 或清空。";
    } finally {
      if (token===this.reading) {
        this.reading = null;
        this.controls();
      }
    }
  }
  upload() {
    const file = this.file;
    if (this.shared) return {url:"/api/import?name="+encodeURIComponent(file.name),body:file};
    const text = this.source();
    const config = {
      harmony:$("makeHarmony").checked,
      melody:$("makeMelody").checked,
      keys:this.selected.filter(k=>k!==0),
      lyrics:text.trim() ? {text,format:"auto",language:$("prepareLanguage").value} : null
    };
    const json = new TextEncoder().encode(JSON.stringify(config));
    const length = new ArrayBuffer(4);
    new DataView(length).setUint32(0,json.byteLength,false);
    // Keep the file as a Blob part so no JS-sized copy of the recording is needed.
    return {url:"/api/prepare?name="+encodeURIComponent(file.name),body:new Blob([length,json,file])};
  }

  openExport() {
    if (this.open || !this.canStart || !hasStems()) return;
    closePitch();
    this.mode = "export";
    this.target = song.id;
    this.shared = !!song.shared;
    this.issue = "";
    this.keys = new Set([state.key]);
    setText("exportName",song.title);
    $("exportName").title = song.title;
    setText("exportDuration",clock(duration()));
    const contents = [hasBacking() ? "伴奏、主唱与和声" : "伴奏与人声",song.melody && "旋律",song.lyrics && "歌词"];
    setText("exportContents",contents.filter(Boolean).join(" · "));
    setText("pendingLegend",this.shared ? "未包含" : "需制作");
    $("pendingLegend").classList.toggle("unavailable",this.shared);
    this.setCodec("opus");
    $("exportDialog").showModal();
  }
  setCodec(codec) {
    if (this.sending) return;
    this.codec = codec;
    pressed("codecOpus",codec==="opus");
    pressed("codecFlac",codec==="flac");
    this.chips();
  }
  chips() {
    const exporting = this.mode==="export";
    let missing = 0;
    for (const chip of $(exporting ? "exportKeys" : "prepareKeys").children) {
      const k = Number(chip.dataset.key);
      const ready = exporting && (song.keys.includes(k) || !this.shared && k===0);
      const available = exporting ? !this.shared || ready : k!==0;
      const selected = this.keys.has(k);
      if (exporting && !ready && selected) missing++;
      chip.disabled = !available || this.sending;
      chip.setAttribute("aria-pressed",String(selected));
      chip.classList.toggle("ready",ready);
      chip.classList.toggle("pending",exporting && !ready && available);
      chip.title = (k ? keyLabel(k)+" 半音" : "原调")+" · "+
        (exporting ? ready ? "已就绪" : available ? "需制作" : "文件未包含" : k===0 ? "自动包含" : "预先制作");
      chip.setAttribute("aria-label",chip.title);
    }
    if (exporting) {
      const count = this.keys.size;
      const limit = this.maxKeys;
      const hint = limit<(this.shared ? song.keys.length : 13) ? " · 最多 "+limit+" 个" : "";
      setText("exportCount",count ? "已选 "+count+" 个"+hint : "至少选择一个调号");
      setText("exportPlan",!count ? "" : missing ? "先制作 "+missing+" 个调号" :
        this.shared ? "仅限文件内的调号" : "可直接导出");
      // Per-track rate × duration × track count, including base64 expansion.
      const trackSeconds = duration()*(hasBacking()?3:2)*count;
      const bytes = trackSeconds*(this.codec==="opus" ? 256000/8 : 48000*2*3*.62)*4/3;
      setText("exportEstimate",count ? "约 "+SongTransfer.size(bytes) : "未选择调号");
      $("exportEstimate").title = "估算含网页编码开销，实际大小随内容变化。HTML 文件上限 2 GiB。";
    }
    this.controls();
  }

  async confirm(mode) {
    if (!this.open || this.mode!==mode || !this.canStart || $(mode+"Confirm").disabled) return;
    const exporting = mode==="export";
    const id = this.target;
    const keys = this.selected;
    if (exporting && (!keys.length || keys.length>this.maxKeys || id!==song?.id ||
        this.shared && keys.some(key=>!song.keys.includes(key)))) return;
    const {url,body} = exporting ? {url:songURL(id,"export"),body:JSON.stringify({keys,codec:this.codec})} : this.upload();
    const type = exporting ? "application/json" : "application/octet-stream";
    this.sending = true;
    this.issue = dismissed = "";
    finishMix();
    queuedMix = null;
    if (exporting) processing = "正在提交导出…";
    else importing = "正在导入 · "+this.file.name;
    this.chips();
    render();
    let done = false;
    try {
      await enqueue(async () => {
        if (exporting && state.song!==id) throw new Error("已切换歌曲，请重新选择。");
        if (state.job && !state.job.error) throw new Error("请等待当前任务完成。");
        const previous = state.export?.id;
        const result = await request(url,{method:"POST",headers:{"Content-Type":type},body});
        if (exporting) {
          // In-memory ownership only. Other pages and reloads must never start a download.
          this.watch = {id:result.job?.export_id,previous,song:id,keys};
          if (result.job && !result.job.error && !this.watch.id) this.watch.previous = result.export?.id ?? previous;
        }
        accept(result);
      });
      done = true;
    } catch (err) {
      this.issue = err.message;
    } finally {
      this.sending = false;
      if (exporting) processing = "";
      else importing = "";
      if (done) this.close();
      else this.chips();
      render();
    }
  }
  checkDownload() {
    const watch = this.watch, record = state.export, job = state.job;
    const matches = record && record.song===watch.song &&
      (watch.id ? record.id===watch.id : record.id!==watch.previous) &&
      Array.isArray(record.keys) && record.keys.length===watch.keys.length &&
      watch.keys.every(k=>record.keys.includes(k));
    if (job?.error && (!watch.id || !job.export_id || watch.id===job.export_id)) {
      this.watch = null;
      return;
    }
    if (!matches && job && !job.error && (!watch.id || !job.export_id || watch.id===job.export_id)) return;
    this.watch = null;
    if (!matches) return;
    if (typeof record.id!=="string" || !/^[A-Za-z0-9_-]+$/.test(record.id) ||
        record.url!=="/api/exports/"+record.id) {
      errorMessage("下载地址无效，请重新导出。");
      return;
    }
    const file = $("downloadFile");
    file.download = typeof record.filename==="string" && /^[^\\/:*?"<>|\x00-\x1f]+\.html$/i.test(record.filename) ?
      record.filename : "演唱文件.html";
    file.href = record.url;
    setText("downloadName",file.download+" · "+SongTransfer.size(record.bytes));
    $("downloadName").title = file.download;
    show("downloadBar",true);
    try { file.click(); }
    catch { errorMessage("请点击“下载演唱文件”保存到本机。"); }
  }
}
