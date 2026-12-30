"use strict";

// The exported document is self-contained. Even a missing adapter must not
// fall through to HTTP, native device discovery or saved desktop settings.
const playerTitle = document.title;
const offlinePlayer = window.MingChangOffline;
const isOffline = !!offlinePlayer || document.documentElement.classList.contains("offline") ||
  window.location?.protocol==="file:";
let offlineRouteError = "", offlineReadError = "";
const $ = id => document.getElementById(id);
const setText = (id, value) => {
  const node = $(id);
  if (node.textContent !== String(value)) node.textContent = value;
};
const setIcon = (id, name) => {
  const use = $(id).querySelector("use");
  const href = "#i-" + name;
  if (use.getAttribute("href") !== href) use.setAttribute("href",href);
};
const show = (id, visible) => { $(id).hidden = !visible; };
const enable = (id, yes) => { $(id).disabled = !yes; };
const pressed = (id, yes) => $(id).setAttribute("aria-pressed",String(!!yes));
const view = new MelodyView($("plot"),$("overview"),$("phrase"));
const songURL = (id,resource) => "/api/song/" + encodeURIComponent(id) + "/" + resource;
let state, song, online = false, pending = 0, serial = 0, chain = Promise.resolve();
let clockAt = 0, scrubTime = null, drag = null, toastTimer;
let dismissed = "", importing = "", selecting = null, processing = "";
const duration = () => Number(state?.player.duration || song?.duration || 0);
const busy = () => !!(processing || state?.job && !state.job.error);
const usable = () => !!(online && song && !selecting && !importing);
const hasStems = () => !!(song?.ready && state.mode==="stems");
const hasBacking = () => hasStems() && state.player.has_backing===true;

function errorMessage(message) {
  setText("toast",message);
  show("toast",true);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => show("toast",false),5600);
}

async function request(url,options = {}) {
  if (isOffline) {
    if (!offlinePlayer?.request) throw new Error("离线播放器未能载入，请重新打开完整的演唱文件。");
    if (options.method==="POST" && (url!=="/api/action" ||
        !["play","pause","seek","pitch","mix"].includes(JSON.parse(options.body).action))) {
      throw new Error("演唱文件不支持此操作。");
    }
    return offlinePlayer.request(url,options);
  }
  let res;
  try {
    res = await fetch(url,{cache:"no-store", ...options});
  } catch {
    if (options.method==="POST" && (url.startsWith("/api/prepare?") || url.startsWith("/api/import?"))) {
      throw new Error("上传中断，已保留填写内容。请检查文件是否仍可读取，并确认本地服务正常后重试。");
    }
    throw new Error("无法连接本地播放器，请检查服务是否运行");
  }
  const body = await res.json().catch(() => null);
  if (!res.ok || !body) {
    const failure = new Error(body?.error || "播放器请求失败（" + res.status + "）");
    failure.status = res.status;
    throw failure;
  }
  return body;
}

// Writes are ordered. An old poll must never overwrite a newer command response.
let queuedMix = null;
function enqueue(run) {
  serial++;
  pending++;
  const attempt = async () => {
    try { return await run(); }
    finally { pending--; }
  };
  chain = chain.then(attempt,attempt);
  return chain;
}
function writeLyrics(id,payload) {
  queuedMix = null;
  return enqueue(async () => {
    if (state.song!==id) throw new Error("已切换歌曲，请重新打开歌词。");
    const result = await request(songURL(id,"lyrics"),{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)
    });
    accept(result);
    return result;
  });
}
function send(data, owner) {
  // Replace only the final unsent mix, never cross a transport or selection command.
  if (owner && queuedMix?.owner===owner) {
    Object.assign(queuedMix.data,data);
    return chain;
  }
  queuedMix = owner ? {owner,data} : null;
  return enqueue(async () => {
    if (queuedMix?.data===data) queuedMix = null;
    try {
      // A selection or a job completion may have replaced the loaded tracks.
      if (owner && owner!==strip) return false;
      const result = await request("/api/action", {method:"POST",headers:{"Content-Type":"application/json"},
            body:JSON.stringify(data), keepalive:data.action==="mix"});
      accept(result);
      return true;
    } catch (err) {
      if (data?.action==="configure") setText("deviceError",err.message);
      else if (!isOffline && data?.action==="play" && state.saved_route?.output_id && !state.player.output_id) showRouteError(err.message);
      else errorMessage(err.message);
      return false;
    }
  });
}

let pollTimer, polling = false;
function schedulePoll(delay) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll,delay);
}
async function poll() {
  if (polling) return;
  polling = true;
  const version = serial;
  if (!pending) {
    try {
      const result = await request("/api/state",isOffline ? {} : {signal:AbortSignal.timeout(5000)});
      if (serial===version) accept(result);
    } catch (err) {
      if (serial===version) {
        online = false;
        if (isOffline) offlineReadError = err.message || "无法读取演唱文件。";
        render();
      }
    }
  }
  const delay = !online ? 1600 : document.hidden ? 1500 : state.player.playing ? 95 : busy() ? 450 : 800;
  polling = false;
  if (!isOffline || offlinePlayer?.request) schedulePoll(delay);
}

function accept(next) {
  const change = state?.song !== next.song;
  if (next.player.playing && !state?.player.playing) schedulePoll(80);
  if (change) {
    scrubTime = drag = null;
    ++seekCount;
    closePitch();
  }
  online = true;
  clockAt = performance.now();
  state = next;
  song = state.songs.find(item => item.id===state.song);
  syncMix();
  render();
}

function renderNotice() {
  const job = state?.job;
  const failed = state?.player.error || job?.error || offlineRouteError;
  const other = job && job.song!==state.song ? state.songs.find(s=>s.id===job.song)?.title : "";
  const task = job && [other,job.error || job.task].filter(Boolean).join(" · ");
  const ongoing = !!(importing || processing || job && !job.error);
  const message = !online ? isOffline ? offlineReadError || offlineRouteError || "正在读取演唱文件…" :
    "本地播放器连接中断，正在重试…" :
    [importing,processing || task,state?.player.error,offlineRouteError].filter(Boolean).join("　|　") || state.message;
  if (dismissed && dismissed!==message) dismissed = "";
  setText("noticeText",message || "");
  $("noticeText").title = message || "";
  $("notice").classList.toggle("err",!!failed && !processing || !online);
  $("notice").classList.toggle("busy",online && ongoing);
  show("dismiss",online && !ongoing);
  show("notice",!!message && message!==dismissed);
}
$("dismiss").onclick = () => { dismissed = $("noticeText").textContent; renderNotice(); };

function render() {
  renderNotice();
  transfer?.sync();
  if (!isOffline) enable("audio",online);
  if (!state) return;
  const p = state.player;
  renderLibrary();
  renderRouting();
  renderMix();
  renderPitch();
  updateMelody();
  lyrics.sync();
  const canSeek = usable() && duration()>0;
  for (const id of ["back","forward","play","progress"]) enable(id,canSeek);
  if (isOffline) renderRepeat();
  const index = state.songs.indexOf(song);
  enable("previous",usable() && index>0);
  enable("next",usable() && index<state.songs.length-1);
  const playLabel = p.playing ? "暂停" : "播放";
  setIcon("play",p.playing ? "pause":"play");
  $("play").title = !isOffline && !p.output_id && !p.playing ?
    (state.saved_route?.output_id ? "恢复已保存通道并播放（空格）" : "先选择播放输出") : playLabel+"（空格）";
  $("play").setAttribute("aria-label",playLabel);
  $("progress").max = duration() || 1;
  $("plot").setAttribute("aria-valuemax",duration());
  setText("total",clock(duration()));
  drawTime();
}

// The library only changes on import, selection or a processing result.
let libraryKey = "", coverKey = "";
function coverSource(item) {
  if (!item) return "";
  if (isOffline) {
    const url = offlinePlayer?.coverUrl;
    return typeof url==="string" && url.startsWith("blob:") ? url : "";
  }
  return item.cover ? songURL(item.id,"cover") : "";
}
function renderLibrary() {
  const current = coverSource(song);
  if (current!==coverKey) {
    coverKey = current;
    show("cover",false);
    if (current) $("cover").src = current;
    else $("cover").removeAttribute("src");
  }
  const title = song?.title || (isOffline ? "无法载入演唱文件" : "未选择歌曲");
  const artist = song ? song.artist || "本地音频" : isOffline ? "请检查文件是否完整" : "从曲库选择或导入歌曲";
  setText("title",title);
  setText("artist",artist);
  $("title").title = title;
  $("artist").title = artist;
  setText("mode",hasBacking() ? "三轨" : hasStems() ? "双轨" : "原曲");
  $("mode").title = hasBacking() ? "伴奏、主唱、和声" : hasStems() ? "伴奏、人声" : "原曲播放";
  $("mode").classList.toggle("raw",!hasStems());
  show("mode",song);
  document.title = song ? title+" · "+playerTitle : playerTitle;
  if (isOffline) return;
  const query = $("search").value.trim().toLocaleLowerCase();
  const signature = JSON.stringify([state.songs,state.song,query]);
  if (libraryKey===signature) return;
  libraryKey = signature;
  setText("count",state.songs.length);
  const list = $("songs");
  const fragment = document.createDocumentFragment();
  for (const item of state.songs) {
    if (!((item.title+" "+item.artist).toLocaleLowerCase().includes(query))) continue;
    const button = document.createElement("button");
    button.className = "song";
    button.dataset.song = item.id;
    button.setAttribute("aria-current",String(item.id===state.song));
    button.title = [item.title,item.artist,item.harmony?"三轨就绪":item.ready?"双轨就绪":"原曲"].filter(Boolean).join(" · ");
    button.innerHTML = '<span class="thumbnail"><svg class="icon"><use href="#i-music"/></svg></span>' +
      '<span class="row-info"><strong></strong><small></small></span><time></time>';
    button.querySelector("strong").textContent = item.title;
    button.querySelector("small").textContent = [item.shared && "演唱文件",item.artist].filter(Boolean).join(" · ") || "本地音频";
    button.querySelector("time").textContent = clock(item.duration);
    const cover = coverSource(item);
    if (cover) {
      const img = new Image();
      img.loading = "lazy";
      img.alt = "";
      img.onerror = () => img.remove();
      img.src = cover;
      button.firstChild.append(img);
    }
    button.onclick = () => selectSong(item);
    fragment.append(button);
  }
  if (!fragment.childNodes.length) {
    const msg = document.createElement("p");
    msg.textContent = query ? "没有匹配的歌曲" : "曲库为空";
    fragment.append(msg);
  }
  list.replaceChildren(fragment);
}
$("cover").onload = () => show("cover",!!coverKey);
$("cover").onerror = () => show("cover",false);
$("searchToggle").onclick = () => {
  const open = $("search").hidden;
  show("search",open);
  $("searchToggle").setAttribute("aria-expanded",String(open));
  setIcon("searchToggle",open?"close":"search");
  if (open) $("search").focus();
  else {
    $("search").value = "";
    renderLibrary();
  }
};
$("search").oninput = renderLibrary;
$("search").onkeydown = e => { if (e.key==="Escape") $("searchToggle").click(); };

async function selectSong(item) {
  if (isOffline || !online || !item || importing || item.id===(selecting?.id ?? state.song)) return;
  finishMix();
  const selection = {id:item.id};
  selecting = selection;
  render();
  const ok = await send({action:"select",id:item.id});
  if (selecting!==selection) return;
  selecting = null;
  render();
  if (ok) $("songs").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
}
$("previous").onclick = () => selectSong(state.songs[state.songs.indexOf(song)-1]);
$("next").onclick = () => selectSong(state.songs[state.songs.indexOf(song)+1]);

if (!isOffline) {
  $("import").onclick = () => $("files").click();
  $("files").onchange = e => { transfer.openImport([...e.target.files]); e.target.value = ""; };
}
document.addEventListener("dragover",e => {
  if (!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault();
  show("drop",!isOffline && online && !importing && !$("settings").open && !$("lyricsDialog").open && !transfer.open);
});
document.addEventListener("dragleave",e => { if (!e.relatedTarget) show("drop",false); });
document.addEventListener("drop",e => {
  e.preventDefault();
  show("drop",false);
  if (isOffline) return;
  const files = [...e.dataTransfer.files];
  if (!files.length || $("settings").open) return;
  if (transfer.open) transfer.drop(files);
  else if ($("lyricsDialog").open || files.some(file=>LyricsView.accepts(file))) lyrics.drop(files);
  else transfer.openImport(files);
});

// Device discovery is deliberately separate from opening the dialog and polling state.
let devices = [], scanning = false, applying = false;
const device = id => devices.find(d => d.id===id);
// Labels survive a reload in this tab. Never use them for selection or configuration.
let deviceLabels = [];
try {
  const labels = !isOffline && JSON.parse(sessionStorage.getItem("audioLabels"));
  if (Array.isArray(labels)) deviceLabels = labels;
} catch { /* Storage is optional. */ }
const labelFor = id => device(id) || deviceLabels.find(d=>d.id===id);
const rateLabel = d => d.rate ? " · " + d.rate/1000 + " kHz" : "";
function preferredRoute() {
  const p = state.player, saved = state.saved_route;
  if (!p.output_id) return saved || p;
  // Reuse names only for the same active selection. A device refresh may reveal a rename.
  const matches = saved && ["output_id","left","right","input_id","input_channel"].every(key=>p[key]===saved[key]);
  return matches ? {...saved,...p} : p;
}
function routeLabel(route, side) {
  const id = route[side+"_id"];
  if (!id) return side==="input" ? "输入关闭" : "未选择输出";
  const saved = state.saved_route;
  const name = saved?.[side+"_id"]===id && saved[side+"_name"];
  const d = labelFor(id);
  const api = /^(wasapi|asio)-/i.exec(id)?.[1].toUpperCase() || d?.api;
  return [api,name || d?.name].filter(Boolean).join(" · ") || id;
}
function renderRouting() {
  if (isOffline) {
    if (!offlineRouteError) {
      try { offlinePlayer.renderRouting(); }
      catch { unavailableRoute(); }
    }
    return;
  }
  const p = state.player, r = preferredRoute(), saved = state.saved_route;
  const waiting = !p.output_id && !!saved?.output_id;
  const out = labelFor(r.output_id);
  setText("outName",routeLabel(r,"output"));
  setText("inName",routeLabel(r,"input"));
  setText("outChannels",r.output_id ? (waiting ? "已保存 · " : "")+"左 "+r.left+"　右 "+r.right+
    (!waiting && out ? rateLabel(out) : "") : "离线可调音与变调");
  setText("inChannels",r.input_id ? (waiting ? "已保存 · " : "")+"通道 "+r.input_channel : "通道 —");
  setText("audioLabel",r.output_id ? "音频设置" : "设置输出");
  $("audio").classList.toggle("unrouted",!r.output_id);
  $("audio").title = waiting ? "播放时自动恢复已保存的通道" :
    r.output_id ? "音频设置" : "试唱前请手动选择输出设备和通道";
  $("output").title = $("outName").textContent + "　" + $("outChannels").textContent;
  $("input").title = $("inName").textContent + "　" + $("inChannels").textContent;
  show("savedRoute",!!saved?.output_id);
  if (saved?.output_id) {
    const detail = key => saved[key]+(saved[key+"_name"] ? "（"+saved[key+"_name"]+"）" : "");
    setText("savedStatus",waiting ? "已保存 · 播放时自动恢复" : "上次保存的通道");
    setText("savedOutput",routeLabel(saved,"output")+"　左 "+detail("left")+"　右 "+detail("right"));
    setText("savedInput",routeLabel(saved,"input")+(saved.input_id ? "　通道 "+detail("input_channel") : ""));
  }
  ["levelL","levelR","levelIn"].forEach((id,i)=>{
    const amp = online ? p.peaks[i] : 0;
    const db = amp>0 ? 20*Math.log10(amp) : -Infinity;
    $(id).style.setProperty("--blank",clamp(-db/60*100,0,100)+"%");
    $(id).title = (amp>0 ? db.toFixed(1) : "−∞")+" dBFS";
  });
}
function options(id,items,empty,selected) {
  const el = $(id);
  el.replaceChildren();
  if (empty) el.add(new Option(empty,""));
  for (const [value,name] of items) el.add(new Option(name,value));
  if (items.some(([v])=>v===selected)) el.value = selected;
  el.disabled = items.length===0;
}
function channels(id,items,selected,name) {
  const match = items[selected-1]!==undefined && (!name || items[selected-1]===name);
  options(id,items.map((name,i)=>[i+1,(i+1)+" · "+name]),!items.length ? "—" :
    match ? "" : "请重新选择通道",match ? selected : null);
}
function deviceOptions(items) {
  return items.map(d=>[d.id,d.api+" · "+d.name+rateLabel(d)]);
}
function changeInput() {
  const d = device($("inDevice").value), r = preferredRoute();
  const same = d && d.id===r.input_id;
  channels("inChannel",d?.inputs || [],same ? r.input_channel : 1,same && r.input_channel_name);
  validateRoute();
}
function changeOutput(restore) {
  const out = device($("outDevice").value), r = preferredRoute();
  const same = out && out.id===r.output_id;
  channels("left",out?.outputs || [],same ? r.left : 1,same && r.left_name);
  channels("right",out?.outputs || [],same ? r.right : 2,same && r.right_name);
  const inputs = devices.filter(d => d.inputs.length && d.api===out?.api &&
    (out.api!=="ASIO" || out.id===d.id));
  const requested = restore && same && r.input_id;
  const missing = requested && !inputs.some(d=>d.id===requested && (!r.input_name || r.input_name===d.name));
  const items = deviceOptions(inputs);
  // A lost input must be explicitly disabled, never silently removed on Apply.
  if (missing) items.unshift(["?","请确认输入或关闭"]);
  options("inDevice",items,"关闭输入",missing ? "?" : requested);
  changeInput();
}
function validateRoute() {
  const duplicate = !!$("left").value && $("left").value===$("right").value;
  const missing = $("outDevice").value && (!$("left").value || !$("right").value ||
    ($("inDevice").value && !$("inChannel").value));
  setText("deviceError",duplicate ? "左、右声道请选择不同的输出通道" : missing ?
    "已存通道不可用或名称已变化，请重新选择通道或确认关闭输入。" : "");
  enable("apply",online && !applying && !scanning && $("outDevice").value && !missing && !duplicate);
}
function populateDevices() {
  const r = preferredRoute();
  const outputs = devices.filter(d=>d.outputs.length>=2);
  const match = outputs.find(d=>d.id===r.output_id && (!r.output_name || r.output_name===d.name));
  options("outDevice",deviceOptions(outputs),devices.length?"选择输出设备":"请先刷新设备",match?.id);
  changeOutput(true);
  if (devices.length && r.output_id && !match) {
    setText("deviceError","已存输出不可用或名称已变化，请手动选择设备。");
  }
}
function showRouteError(reason) {
  devices = [];
  setText("deviceStatus","");
  $("audio").click();
  setText("deviceError",reason+"　请手动刷新设备并核对通道，已保存的设置仍保留。");
}
function bindNativeAudio() {
  $("outDevice").onchange = () => changeOutput(false);
  $("left").onchange = $("right").onchange = $("inChannel").onchange = validateRoute;
  $("inDevice").onchange = changeInput;
  $("audio").onclick = () => {
    populateDevices();
    if (!$("settings").open) $("settings").showModal();
  };
  $("close").onclick = $("cancel").onclick = () => $("settings").close();
  $("refresh").onclick = async () => {
    if (scanning || applying) return;
    scanning = true;
    enable("refresh",false);
    validateRoute();
    setText("deviceStatus","正在枚举音频设备…");
    try {
      const data = await request("/api/devices");
      devices = data.devices.filter(d=>data.devices.filter(item=>item.id===d.id).length===1).sort((a,b)=>Number(b.api==="ASIO")-Number(a.api==="ASIO"));
      deviceLabels = devices.map(({id,name,api,rate})=>({id,name,api,rate}));
      try { sessionStorage.setItem("audioLabels",JSON.stringify(deviceLabels)); } catch { /* Optional. */ }
      const noOutput = !devices.some(d=>d.outputs.length>=2);
      setText("deviceStatus",[data.warning,noOutput && "没有可用的立体声输出，仍可离线处理歌曲。"].filter(Boolean).join(" "));
    } catch (err) {
      devices = [];
      setText("deviceStatus",err.message);
    } finally {
      scanning = false;
      enable("refresh",true);
      populateDevices();
      renderRouting();
    }
  };
  $("routing").onsubmit = async e => {
    e.preventDefault();
    if ($("apply").disabled) return;
    applying = true;
    validateRoute();
    enable("refresh",false);
    const ok = await send({action:"configure",output_id:$("outDevice").value,
      left:Number($("left").value),right:Number($("right").value),input_id:$("inDevice").value||null,
      input_channel:Number($("inChannel").value)||null});
    applying = false;
    enable("refresh",true);
    if (ok) $("settings").close();
    else enable("apply",true);
  };
}

// A missing melody is an explicit processing step. Only load data for the active song.
let melodyId, melodyError = "", loading = false, melodyRequest;
function updateMelody() {
  const id = song?.melody ? song.id : null;
  if (melodyId!==id) {
    melodyId = id;
    melodyRequest?.abort();
    melodyError = "";
    view.load();
    loading = !!id;
    if (id) {
      const controller = new AbortController();
      melodyRequest = controller;
      request(songURL(id,"melody"),{signal:controller.signal})
        .then(data => {
          if (controller.signal.aborted) return;
          view.load(data);
          if (!view.hasData) melodyError = "未检测到可显示的旋律";
        })
        .catch(err => { if (!controller.signal.aborted) melodyError = err.message; })
        .finally(() => {
          if (!controller.signal.aborted) {
            loading = false;
            updateMelody();
          }
        });
    }
  }
  show("analysis",!view.hasData);
  const canAnalyze = !isOffline && song && !loading && (song.ready && !song.shared || melodyError);
  show("analyze",canAnalyze);
  enable("analyze",canAnalyze && usable() && (melodyError || !busy()));
  setText("analyze",melodyError ? "重新读取" : "分析旋律");
  setText("reason",loading ? "正在读取旋律…" : melodyError ||
    (!song ? isOffline ? "暂无可显示的旋律" : "选择歌曲后查看旋律" :
    isOffline || song.shared ? "这份演唱文件未附带旋律" :
    !song.ready ? "分离人声与伴奏后可分析旋律" :
    busy() && state.job?.song===song.id ? state.job.task : "分析后可查看主旋律和原唱音高曲线"));
  $("plot").tabIndex = view.hasData ? 0 : -1;
  enable("notes",view.notes.length);
  enable("curve",view.curve.length);
  zoomControls();
}
const spans = [4,6,8,10,15,20,30];
function zoomControls() {
  setText("span",view.span+" s");
  enable("less",view.hasData && view.span<spans.at(-1));
  enable("more",view.hasData && view.span>spans[0]);
}
for (const [id,delta] of [["less",1],["more",-1]]) {
  $(id).onclick = () => {
    view.span = spans[spans.indexOf(view.span)+delta];
    zoomControls();
    view.redraw();
  };
}
for (const [id,prop] of [["notes","showNotes"],["curve","showCurve"]]) {
  $(id).onclick = () => {
    view[prop] = !view[prop];
    pressed(id,view[prop]);
    view.redraw();
  };
}
$("phrase").onclick = () => seek(view.phraseTime);
$("analyze").onclick = () => {
  if (melodyError) {
    melodyId = null;
    updateMelody();
  } else processSong("melody");
};
$("separate").onclick = () => processSong("separate");
$("harmony").onclick = () => processSong("harmony");
async function processSong(action, data = {}) {
  if (!usable() || busy()) return;
  if ((isOffline || song.shared) && (action!=="pitch" || !song.keys.includes(data.semitones))) return;
  finishMix();
  dismissed = "";
  processing = action==="pitch" ? "正在准备"+keyLabel(data.semitones)+(data.semitones?" 半音":"")+"…" :
    ({separate:"正在准备分轨…",harmony:"正在准备和声轨…",melody:"正在准备旋律分析…"})[action];
  render();
  await send({action,...data});
  processing = "";
  render();
}

const keyLabel = key => key ? (key>0 ? "+" : "−")+Math.abs(key) : "原调";
for (let key=-6; key<=6; key++) {
  const button = document.createElement("button");
  button.textContent = keyLabel(key);
  button.dataset.key = key;
  button.onclick = () => changeKey(key);
  $("keyList").append(button);
}
function nextKey(direction) {
  for (let k=state.key+direction; k>=-6 && k<=6; k+=direction) {
    if (!(isOffline || song?.shared) || song?.keys.includes(k)) return k;
  }
  return null;
}
function renderPitch() {
  const enabled = usable() && hasStems() && !busy();
  const shared = isOffline || !!song?.shared;
  const engine = shared ? "演唱文件" : state.pitch_engine || "";
  setText("keyLegend",shared ? "绿点表示文件内含的调号" : "原调直通 · 绿点表示已就绪");
  show("keyHint",!shared);
  setText("pitchEngine",engine);
  setText("key",keyLabel(state.key));
  const current = state.key ? keyLabel(state.key)+" 半音" : "原调直通";
  $("pitchMenu").title = !hasStems() ? "分轨后可升降调" :
    [current,engine,shared ? "仅可使用内含调号" : "选择 −6 到 +6 半音"].filter(Boolean).join(" · ");
  $("pitchMenu").setAttribute("aria-label","升降调，当前"+current);
  enable("pitchMenu",enabled);
  for (const [id,delta] of [["down",-1],["up",1]]) {
    const key = nextKey(delta);
    enable(id,enabled && key!==null);
    const title = shared ? key===null ? "没有其他可用调号" : "切换到"+keyLabel(key) : delta>0 ? "升半音" : "降半音";
    $(id).title = title;
    $(id).setAttribute("aria-label",title);
  }
  const reset = !!state.key && (!shared || song?.keys.includes(0));
  show("resetKey",reset);
  enable("resetKey",enabled && reset);
  if (!enabled) closePitch();
  if (!$("keys").hidden) {
    for (const el of $("keyList").children) {
      const key = Number(el.dataset.key);
      const ready = !shared && key===0 || song.keys.includes(key);
      el.disabled = shared && !ready;
      el.classList.toggle("ready",ready);
      el.setAttribute("aria-pressed",String(state.key===key));
      el.title = (key ? keyLabel(key)+" 半音" : "原调") + (ready ? " · 已就绪" : shared ? " · 文件中不含此调" : " · 后台生成");
      el.setAttribute("aria-label",el.title);
    }
  }
}
function changeKey(semitones) {
  closePitch();
  if (Number.isInteger(semitones) && state.key!==semitones) processSong("pitch",{semitones});
}
function closePitch() {
  show("keys",false);
  $("pitchMenu").setAttribute("aria-expanded","false");
}
$("pitchMenu").onclick = () => {
  show("keys",$("keys").hidden);
  $("pitchMenu").setAttribute("aria-expanded",String(!$("keys").hidden));
  renderPitch();
};
document.addEventListener("pointerdown",e=>{ if (!e.target.closest(".pitch")) closePitch(); });
$("up").onclick = () => changeKey(nextKey(1));
$("down").onclick = () => changeKey(nextKey(-1));
$("resetKey").onclick = () => changeKey(0);

// The server owns the actual gains. Restore muted faders per song and per
// loaded layout. Never use a dual-track total vocal gain as a lead gain.
const profiles = new Map();
const defaults = {inst:.7, vocals:.35, backing:.30};
const presets = {
  pure:["inst"], withBacking:["inst","backing"], backingOnly:["backing"],
  vocalsOnly:["vocals"], fullMix:["inst","vocals","backing"]
};
let strip = null, guide = null;

function syncMix() {
  const scope = hasStems() ? JSON.stringify([song.id,hasBacking()]) : null;
  if ((strip?.scope ?? null)!==scope) {
    if (strip?.frame) cancelAnimationFrame(strip.frame);
    // An external switch must not restore the previous guide into the new song.
    guide = null;
    strip = null;
    if (scope) {
      if (!profiles.has(scope)) profiles.set(scope,{...defaults});
      const tracks = hasBacking() ? ["inst","vocals","backing"] : ["inst","vocals"];
      strip = {scope,tracks,values:{},levels:profiles.get(scope),writes:0,frame:null};
    }
  }
  if (!strip || strip.writes || strip.frame) return;
  for (const name of strip.tracks) {
    const level = clamp(Number(state.player[name]) || 0,0,1);
    strip.values[name] = level;
    if (level>0) strip.levels[name] = level;
  }
}

function renderMix() {
  const triple = hasBacking();
  const enabled = usable() && !!strip;
  show("original",!strip && !isOffline);
  show("stems",strip);
  show("backingTrack",triple);
  show("harmony",!isOffline && strip && !triple && !song.shared);
  enable("harmony",!isOffline && enabled && !triple && !song.shared && !busy());
  setText("harmonyLabel",song?.harmony ? "载入三轨" : "分离和声");
  enable("guide",enabled);
  for (const name of Object.keys(defaults)) {
    const available = enabled && strip.tracks.includes(name) && (name!=="vocals" || !guide);
    enable(name,available);
    enable(name+"Toggle",available);
  }
  for (const [id,names] of Object.entries(presets)) {
    const available = triple || !["withBacking","backingOnly"].includes(id);
    show(id,available);
    enable(id,available && enabled && !guide);
    if (!strip || !available) continue;
    pressed(id,strip.tracks.every(name=>(strip.values[name]>0)===names.includes(name)));
    const levels = strip.tracks.filter(name=>names.includes(name)).map(name=>
      trackName(name)+" "+percent(strip.values[name] || strip.levels[name]));
    $(id).title = levels.join(" · ");
  }
  if (!strip) {
    setText("source",!song ? "未载入音频" : song.ready ? (song.harmony?"三轨已就绪":"双轨已就绪") : "原曲模式");
    setText("sourceHint",!song ? "导入本地音频开始练唱" :
      song.ready ? "切换后可独立调节各轨音量" : "分离后可调节人声、升降调，或继续分离和声");
    setText("separate",song?.ready ? (song.harmony?"载入三轨":"载入双轨") : "分离人声与伴奏");
    show("separate",!isOffline && song && !song.shared);
    enable("separate",!isOffline && usable() && !song.shared && !busy());
    return;
  }
  const voice = trackName("vocals");
  setText("vocalsLabel",voice);
  setText("vocalsOnly","只听"+voice);
  setText("mixHint",triple ? "H 和声 · 长按导唱提示" : "长按导唱提示");
  $("vocals").setAttribute("aria-label",voice+"音量");
  $("vocalsToggle").setAttribute("aria-label",voice+"开关");
  for (const name of strip.tracks) {
    const gain = strip.values[name], active = gain>0;
    const value = percent(gain);
    $(name).value = Math.round(gain*100);
    $(name).style.setProperty("--value",value);
    $(name).setAttribute("aria-valuetext",value);
    setText(name+"Value",value);
    $(name+"Track").classList.toggle("muted",!active);
    pressed(name+"Toggle",active);
    $(name+"Toggle").title = (active ? "关闭" : "开启")+trackName(name)+
      (active ? "" : " · 恢复至 "+percent(strip.levels[name]))+(name==="backing"?"（H）":"");
  }
  pressed("guide",strip.values.vocals>0);
}
function trackName(name) {
  return name==="inst" ? "伴奏" : name==="backing" ? "和声" : hasBacking() ? "主唱" : "人声";
}
const percent = value => Math.round(value*100)+"%";

async function writeMix(owner) {
  if (!owner || owner!==strip) return;
  cancelAnimationFrame(owner.frame);
  owner.frame = null;
  owner.writes++;
  const body = {action:"mix"};
  for (const name of owner.tracks) body[name] = owner.values[name];
  await send(body,owner);
  if (!--owner.writes && owner===strip && !owner.frame) {
    syncMix();
    renderMix();
  }
}
function finishMix() {
  endGuide(true);
  if (strip?.frame) writeMix(strip);
}
function setGain(name,value,dragging=false) {
  const owner = strip;
  if (!owner?.tracks.includes(name)) return;
  owner.values[name] = value;
  if (value>0) owner.levels[name] = value;
  renderMix();
  if (!dragging) return writeMix(owner);
  if (!owner.frame) owner.frame = requestAnimationFrame(()=>writeMix(owner));
}
for (const name of Object.keys(defaults)) {
  $(name).oninput = e => {
    if (!$(name).disabled) setGain(name,clamp(Number(e.target.value)/100,0,1),true);
  };
  $(name+"Toggle").onclick = () => {
    if (!$(name+"Toggle").disabled) setGain(name,strip.values[name] ? 0 : strip.levels[name]);
  };
}
for (const [id,names] of Object.entries(presets)) {
  $(id).onclick = () => {
    if (!usable() || !strip || guide || $(id).disabled) return;
    for (const name of strip.tracks) {
      strip.values[name] = names.includes(name) ? strip.values[name] || strip.levels[name] : 0;
    }
    renderMix();
    writeMix(strip);
  };
}
function startGuide(pointer) {
  if (guide || $("guide").disabled || !strip) return;
  guide = {pointer,since:performance.now(),level:strip.values.vocals};
  if (!guide.level) setGain("vocals",strip.levels.vocals);
  else renderMix();
}
function endGuide(cancelled=false) {
  if (!guide || !strip) return;
  const {since,level} = guide;
  guide = null;
  const restore = cancelled || performance.now()-since>=320;
  const target = restore ? level : level>0 ? 0 : strip.levels.vocals;
  if (strip.values.vocals!==target) setGain("vocals",target);
  else renderMix();
}
$("guide").onpointerdown = e => {
  if (e.button!==0 || guide) return;
  e.preventDefault();
  $("guide").setPointerCapture(e.pointerId);
  startGuide(e.pointerId);
};
$("guide").onpointerup = e => { if (guide?.pointer===e.pointerId) endGuide(); };
$("guide").onpointercancel = $("guide").onlostpointercapture = e => {
  if (guide?.pointer===e.pointerId) endGuide(true);
};
$("guide").oncontextmenu = e => e.preventDefault();
$("guide").onclick = e => { if (!e.detail && !guide) $("vocalsToggle").click(); };
window.addEventListener("blur",()=>endGuide(true));
window.addEventListener("pagehide",()=>endGuide(true));
document.addEventListener("visibilitychange",()=>{ if (document.hidden) endGuide(true); });

// Scrubbing takes priority over either clock. Only the desktop service needs interpolation.
function position() {
  if (!state) return 0;
  const p = state.player;
  if (scrubTime!==null) return clamp(scrubTime,0,duration());
  if (isOffline) {
    let t;
    try { t = offlinePlayer?.position?.(); } catch { /* Fall back to the last state sample. */ }
    return clamp(Number.isFinite(t) ? t : p.position,0,duration());
  }
  const delta = online && p.playing ? clamp((performance.now()-clockAt)/1000,0,.35) : 0;
  return clamp(p.position+delta,0,duration());
}
function drawTime() {
  const t = position(), d = duration();
  const stamp = clock(t);
  setText("elapsed",stamp);
  if (scrubTime===null || drag) $("progress").value = t;
  $("progress").style.setProperty("--value",(d ? t/d*100 : 0)+"%");
  $("progress").setAttribute("aria-valuetext",stamp);
  $("plot").setAttribute("aria-valuenow",t.toFixed(2));
  $("plot").setAttribute("aria-valuetext",stamp);
  view.draw(t,d,state?.key??0);
  lyrics.tick(t);
}
function animate() {
  if (online && state?.player.playing && scrubTime===null) drawTime();
  requestAnimationFrame(animate);
}
let seekCount = 0;
async function seek(seconds) {
  if (!usable() || !duration()) return;
  const target = clamp(seconds,0,duration());
  const version = ++seekCount;
  scrubTime = target;
  $("progress").value = target;
  drawTime();
  await send({action:"seek",seconds:target});
  if (version===seekCount && !drag) {
    scrubTime = null;
    drawTime();
  }
}
$("progress").oninput = e => { scrubTime = Number(e.target.value); drawTime(); };
$("progress").onchange = e => seek(Number(e.target.value));
$("progress").onpointermove = e => {
  const rect = e.target.getBoundingClientRect();
  const x = clamp(e.clientX-rect.left,0,rect.width);
  show("preview",true);
  setText("preview",clock(clamp((x-6)/(rect.width-12),0,1)*duration()));
  $("preview").style.left = clamp(x,30,rect.width-30)+"px";
};
$("progress").onpointerleave = $("progress").onpointerup = () => show("preview",false);
$("progress").onpointercancel = () => { scrubTime = null; show("preview",false); drawTime(); };
$("plot").onpointerdown = e => {
  if (!usable() || drag || !view.hasData || e.button!==0) return;
  e.target.setPointerCapture(e.pointerId);
  drag = {x:e.clientX,time:position(),start:view.start,scale:view.scale,id:e.pointerId};
  scrubTime = drag.time;
};
$("plot").onpointermove = e => {
  if (drag?.id!==e.pointerId) return;
  scrubTime = clamp(drag.time+(drag.x-e.clientX)/drag.scale,0,duration());
  drawTime();
};
$("plot").onpointerup = e => {
  if (drag?.id!==e.pointerId) return;
  const offset = e.clientX-e.target.getBoundingClientRect().left-view.left;
  const target = Math.abs(drag.x-e.clientX)<4 ? drag.start+offset/drag.scale : scrubTime;
  drag = null;
  seek(target);
};
$("plot").onpointercancel = $("plot").onlostpointercapture = e => {
  if (drag?.id===e.pointerId) { drag=scrubTime=null; drawTime(); }
};
$("play").onclick = async () => {
  if (!isOffline && !state.player.playing && !state.player.output_id && !state.saved_route?.output_id) return $("audio").click();
  enable("play",false);
  await send({action:state.player.playing?"pause":"play"});
  render();
};
$("back").onclick = () => seek(position()-5);
$("forward").onclick = () => seek(position()+5);

document.addEventListener("keydown",e => {
  if (e.altKey || e.ctrlKey || e.metaKey || e.isComposing || $("settings").open || $("lyricsDialog").open || transfer?.open) return;
  if (e.key==="Escape") { closePitch(); endGuide(true); }
  if (e.target.closest("select,input[type=search]")) return;
  if (e.code==="KeyH" && hasBacking()) {
    e.preventDefault();
    if (!e.repeat) $("backingToggle").click();
  } else if (e.code==="KeyG" || e.target===$("guide") && e.code==="Space") {
    e.preventDefault();
    if (!e.repeat) startGuide("key");
  } else if (e.code==="Space" && !e.target.closest("button")) {
    e.preventDefault();
    if (!e.repeat) $("play").click();
  } else if (!e.target.closest("input") || e.target===$("progress")) {
    if (e.key==="ArrowLeft" || e.key==="ArrowRight") {
      e.preventDefault();
      seek(position()+(e.key==="ArrowLeft"?-5:5));
    }
    if (e.target===$("plot") && ["Home","End"].includes(e.key)) {
      e.preventDefault();
      seek(e.key==="Home"?0:duration());
    }
  }
});
document.addEventListener("keyup",e => {
  if (guide?.pointer==="key" && ["Space","KeyG"].includes(e.code)) endGuide();
});
function renderRepeat(toggle=false) {
  const supported = !!(offlinePlayer?.loop && offlinePlayer?.toggleLoop);
  show("repeat",supported && !!song);
  enable("repeat",supported && usable());
  if (!supported) return;
  try {
    const repeat = toggle ? offlinePlayer.toggleLoop() : offlinePlayer.loop();
    pressed("repeat",repeat);
    $("repeat").title = repeat ? "关闭单曲循环" : "开启单曲循环";
  } catch {
    enable("repeat",false);
    $("repeat").title = "单曲循环暂不可用";
  }
}
function unavailableRoute() {
  offlineRouteError = "浏览器音频设置不可用，请使用支持音频输出的浏览器打开。";
  enable("audio",false);
  setText("outName","音频设置不可用");
  renderNotice();
}
function bindOffline() {
  document.documentElement.classList.toggle("offline",true);
  for (const id of ["library","import","export","next","previous","lyricAlign","lyricStart",
    "lyricTiming","lyricEdit","lyricTypes","analyze","harmony","separate"]) show(id,false);
  setText("scanHint","刷新浏览器可用的音频设备。");
  setText("routingHint","输入仅用于电平显示，不回放麦克风。");
  $("repeat").onclick = () => renderRepeat(true);
  if (!offlinePlayer) return;
  try {
    offlinePlayer.bindAudio();
  } catch { unavailableRoute(); }
}

const lyrics = new LyricsView();
const transfer = isOffline ? null : new SongTransfer();
if (isOffline) bindOffline();
else bindNativeAudio();
renderMix();
poll();
animate();
