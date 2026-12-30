(() => {
  "use strict";
  // The UI asks the same questions as it does of the local controller. Only
  // read embedded records here, and let the routing layer own every output.
  const $ = id => document.getElementById(id);
  const rate = 48000, songId = "offline";
  const names = ["inst","vocals","backing"];
  const parts = {inst:"伴奏",vocals:"人声",backing:"和声"};
  const invalid = "单曲文件数据不完整或校验失败，请重新保存文件后打开。";
  const unsupported = "当前浏览器不支持所需的离线音频功能，请使用新版 Edge、Chrome 或 Firefox。";
  const own = (obj,k) => Object.prototype.hasOwnProperty.call(obj,k);
  const bounded = (n,a,b) => Number.isFinite(n) && n>=a && n<=b;
  function requireData(valid) {
    if (!valid) throw new Error("invalid-data");
  }
  // Read DOM text nodes in bounded, quartet-aligned slices. Even a large FLAC
  // never needs a second complete Base64 string or a whole binary string.
  function* decodeBlocks(id,expected) {
    const block = $(id);
    requireData(block && block.tagName==="SCRIPT" && block.type==="application/octet-stream");
    let length=0;
    for (const n of block.childNodes) {
      requireData(n.nodeType===3);
      length+=n.length;
    }
    requireData(length>0 && length%4===0 && (expected===undefined || length===Math.ceil(expected/3)*4));
    const bytes = new Uint8Array(expected===undefined ? length/4*3 : expected);
    let at=0, prefix="", lastYield=0;
    for (const n of block.childNodes) {
      for (let start=0;start<n.length;start+=65536) {
        const chunk=prefix+n.substringData(start,65536);
        const count=chunk.length-(chunk.length%4);
        prefix=chunk.slice(count);
        if (!count) continue;
        const encoded=chunk.slice(0,count);
        if (bytes.setFromBase64) {
          const part=bytes.subarray(at).setFromBase64(encoded);
          requireData(part.read===encoded.length);
          at+=part.written;
        } else {
          const part=atob(encoded);
          for (let i=0;i<part.length;i++) bytes[at++]=part.charCodeAt(i);
        }
        if (at-lastYield>=4*1024*1024) {
          lastYield=at;
          yield;
        }
      }
    }
    requireData(!prefix && (expected===undefined || expected===at));
    return bytes.subarray(0,at);
  }
  function unpack(id,expected) {
    const reader=decodeBlocks(id,expected);
    let step;
    do { step=reader.next(); } while (!step.done);
    return step.value;
  }

  function readManifest() {
    const data = unpack("mc-manifest");
    requireData(data.length <= 16*1024*1024);
    const m = JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(data));
    requireData(m.format==="mingchang-song" && m.version===1 && m.rate===rate &&
      Number.isSafeInteger(m.frames) && bounded(m.frames,1,rate*3600) &&
      ["opus","flac"].includes(m.codec) && typeof m.title==="string" && m.title.trim() &&
      typeof m.artist==="string" && Array.isArray(m.tracks) && bounded(m.tracks.length,1,13) &&
      m.assets && Array.isArray(m.lyrics) && m.lyrics.length<=4000);
    const keys=new Set(), seen=new Set(), duration=m.frames/rate;
    function asset(id,mime) {
      requireData(typeof id==="string" && /^mc-a[0-9]{1,2}$/.test(id) && !seen.has(id));
      const a=m.assets[id];
      requireData(a && a.mime===mime && Number.isSafeInteger(a.bytes) && $(id) &&
        bounded(a.bytes,1,mime==="image/jpeg" ? 12*1024*1024 : 2**31) &&
        typeof a.sha256==="string" && /^[0-9a-f]{64}$/.test(a.sha256));
      seen.add(id);
    }
    if (m.cover!==null) {
      requireData(m.cover==="mc-a0");
      asset(m.cover,"image/jpeg");
    }
    for (const track of m.tracks) {
      requireData(Number.isInteger(track.key) && bounded(track.key,-6,6) && !keys.has(track.key));
      keys.add(track.key);
      for (const name of names) {
        if (name==="backing" && track[name]===null) continue;
        asset(track[name],m.codec==="opus" ? "audio/ogg" : "audio/flac");
      }
    }
    requireData(Object.keys(m.assets).length===seen.size);
    for (let i=0;i<seen.size;i++) requireData(seen.has("mc-a"+i));
    let end=0;
    for (const row of m.lyrics) {
      requireData(typeof row.text==="string" && row.text.trim());
      if (m.lyrics[0].start===null) requireData(row.start===null && row.end===null);
      else {
        requireData(bounded(row.start,end,duration) && bounded(row.end,row.start,duration) && row.end>row.start);
        end=row.end;
      }
    }
    if (m.melody!==null) {
      const melody=m.melody;
      requireData(melody.version===1 && Number.isFinite(melody.duration) &&
        Math.abs(melody.duration-duration)<=.02 && Array.isArray(melody.notes) &&
        Array.isArray(melody.curve) && melody.notes.length<=100000 && melody.curve.length<=400000);
      let last=0;
      for (const n of melody.notes) {
        requireData(bounded(n.start,last,duration) && bounded(n.end,n.start,duration+.000001) &&
          n.end>n.start && Number.isInteger(n.midi) && bounded(n.midi,0,127));
        last=n.start;
      }
      last=0;
      for (const point of melody.curve) {
        requireData(Array.isArray(point) && point.length===2 && bounded(point[0],last,duration+.000001)
          && bounded(point[1],0,127));
        last=point[0];
      }
    }
    return m;
  }

  let manifest=null;
  try { manifest=readManifest(); } catch (_) { /* Refuse playback, but keep the UI local. */ }
  const duration=manifest ? manifest.frames/rate : 0;
  const tracks=manifest ? manifest.tracks : [];
  const keys=tracks.map(t=>t.key).sort((a,b)=>a-b);
  let track=tracks.find(t=>t.key===0) || tracks[0] || null;
  const lines=manifest ? manifest.lyrics : [];
  const revision=lines.length ? "embedded-v1" : "";
  const levels={inst:1,vocals:0,backing:1};
  let routeMessage="", progress="", failure=manifest ? "" : invalid, coverUrl="";
  let context=null, loaded=null, decoding=null, run=null, intent=null;
  let position=0, epoch=0, repeat=false, hidden=false, bound=false, closing=null;

  async function verify(id,bytes) {
    const crypto=window.crypto || globalThis.crypto;
    if (!crypto || !crypto.subtle) throw new Error("unsupported");
    const result=await crypto.subtle.digest("SHA-256",bytes);
    const hex=Array.from(new Uint8Array(result),n=>n.toString(16).padStart(2,"0")).join("");
    requireData(hex===manifest.assets[id].sha256);
  }
  async function loadCover() {
    if (!manifest || !manifest.cover) return;
    try {
      const id=manifest.cover, bytes=unpack(id,manifest.assets[id].bytes);
      await verify(id,bytes);
      if (!hidden) coverUrl=URL.createObjectURL(new Blob([bytes],{type:"image/jpeg"}));
    } catch (_) {
      failure="封面数据无法校验，仍可尝试播放音轨。";
    }
  }
  let coverReady=loadCover();

  function getContext() {
    if (hidden || closing) throw new Error("正在关闭音频输出，请稍后重试。");
    if (context && context.state!=="closed") return context;
    const Audio=window.AudioContext || window.webkitAudioContext;
    if (!Audio) throw new Error(unsupported);
    let ctx;
    try { ctx=new Audio({sampleRate:rate}); }
    catch (_) { throw new Error(unsupported); }
    if (ctx.sampleRate!==undefined && ctx.sampleRate!==rate) {
      Promise.resolve(ctx.close()).catch(()=>{});
      throw new Error("当前浏览器无法以 48 kHz 播放，请使用新版浏览器。");
    }
    context=ctx;
    return ctx;
  }
  function notice(value) { routeMessage=String(value || ""); }
  function currentTime() {
    return run ? Math.min(duration,run.offset+Math.max(0,run.ctx.currentTime-run.when)) : position;
  }
  function release(handle) {
    for (const {src,gain} of handle.nodes) {
      src.onended=null;
      try { src.stop(); } catch (_) {}
      src.disconnect();
      gain.disconnect();
    }
    handle.nodes.length=0;
  }
  function halt() {
    if (!run) return;
    position=currentTime();
    const old=run;
    run=null;
    release(old);
  }
  function pause() {
    epoch++;
    intent=null;
    progress="";
    halt();
  }
  function fail(message) {
    pause();
    failure=message;
  }
  let route=null;
  try {
    route=window.MingChangRouting({getContext,pause,notice});
  } catch (_) {
    failure="音频输出初始化失败，请重新打开完整的单曲文件。";
  }

  async function decodeSet(job) {
    const buffers={}, {ctx,selected,token}=job;
    const channels=names.filter(name=>selected[name]);
    for (let i=0;i<channels.length;i++) {
      const name=channels[i],id=selected[name];
      progress="正在准备"+parts[name]+" "+(i+1)+" / "+channels.length;
      const reader=decodeBlocks(id,manifest.assets[id].bytes);
      let step;
      do {
        await new Promise(resolve=>setTimeout(resolve,0));
        if (token!==epoch) return null;
        step=reader.next();
      } while (!step.done);
      const data=step.value;
      await verify(id,data);
      if (token!==epoch) return null;
      const audio=await new Promise((resolve,reject)=>{
        const decoded=ctx.decodeAudioData(data.buffer,resolve,reject);
        if (decoded && decoded.then) decoded.then(resolve,reject);
      });
      if (token!==epoch) return null;
      // Opus decoders can expose a final partial packet. The playback clock
      // always stops on the manifest's exact frame boundary.
      requireData(audio && audio.numberOfChannels===2 && Number.isFinite(audio.duration) &&
        Math.abs(audio.duration-duration)<=(manifest.codec==="opus" ? .06 : .003));
      buffers[name]=audio;
    }
    return {selected,buffers};
  }
  function start(ctx) {
    const handle={ctx,nodes:[],offset:position,when:0};
    try {
      const bus=route.connect(ctx);
      for (const name of names) {
        if (!loaded.buffers[name]) continue;
        const src=ctx.createBufferSource(),gain=ctx.createGain();
        handle.nodes.push({src,gain,name});
        src.buffer=loaded.buffers[name];
        gain.gain.value=levels[name];
        src.connect(gain);
        gain.connect(bus);
      }
      handle.nodes[0].src.onended=()=>{
        if (run!==handle) return;
        halt();
        if (repeat) {
          position=0;
          drive();
        } else {
          position=duration;
          pause();
        }
      };
      handle.when=ctx.currentTime+.025;
      for (const {src} of handle.nodes) {
        src.start(handle.when,handle.offset);
        src.stop(handle.when+duration-handle.offset);
      }
      run=handle;
    } catch (error) {
      release(handle);
      throw error;
    }
  }

  // One active decode at a time. A pause or pitch selection invalidates the
  // old token. A seek and a mixer change only affect how the result is started.
  function drive() {
    if (!intent || !intent.ready || run || decoding || hidden) return;
    const ctx=intent.ctx;
    if (loaded && loaded.selected===track) {
      progress="";
      try { start(ctx); } catch (_) { fail("无法启动音频输出，请重新打开文件后重试。"); }
      return;
    }
    const job={ctx,selected:track,token:epoch};
    decoding=job;
    decodeSet(job).then(buffers=>{
      if (job.token===epoch && buffers) loaded=buffers;
    }).catch(error=>{
      if (job.token!==epoch) return;
      if (error && error.message==="invalid-data") fail(invalid);
      else if (error && error.message==="unsupported") fail(unsupported);
      else fail("无法解码 "+manifest.codec.toUpperCase()+" 音轨，请使用新版浏览器或尝试另一种编码。");
    }).finally(()=>{
      if (decoding===job) { decoding=null; drive(); }
    });
  }
  function play() {
    if (intent || !track || !route) return;
    if (position>=duration) position=0;
    failure="";
    progress="正在准备播放…";
    const request={ctx:null,ready:false};
    intent=request;
    // Start both operations from this user gesture, before any await. Never
    // attach audio sources until both the context and the route are ready.
    try {
      const ctx=request.ctx=getContext();
      const waking=ctx.state==="running" ? Promise.resolve() : Promise.resolve(ctx.resume());
      let readiness;
      try { readiness=route.prepare(); }
      catch (error) { readiness=Promise.reject(error); }
      Promise.all([waking,readiness]).then(()=>{
        if (intent!==request || hidden) return;
        if (ctx.state!=="running") throw new Error("音频上下文未启动，请再次点击播放。");
        request.ready=true;
        drive();
      }).catch(err=>{
        if (intent===request) fail(err && err.message || "浏览器音频输出启动失败，请重试。");
      });
    } catch (err) {
      if (intent===request) fail(err && err.message || unsupported);
    }
  }
  function seek(seconds) {
    if (!Number.isFinite(seconds)) throw new Error("无效的播放位置。");
    halt();
    position=Math.min(duration,Math.max(0,seconds));
    if (position>=duration) pause();
    else drive();
  }
  function pitch(semitones) {
    const next=tracks.find(t=>t.key===semitones);
    if (!next) throw new Error("演唱文件未包含该调号。");
    if (next===track) return;
    halt();
    epoch++;
    loaded=null;
    track=next;
    failure="";
    if (intent) progress="正在切换调号…";
    drive();
  }
  function mix(body) {
    const updates={};
    for (const name of names) {
      if (!own(body,name)) continue;
      if (!bounded(body[name],0,1)) throw new Error("分轨音量超出范围。");
      if (!track[name]) {
        if (body[name]!==0) throw new Error("当前调号未包含该音轨。");
        continue;
      }
      updates[name]=body[name];
    }
    Object.assign(levels,updates);
    if (!run) return;
    const t=run.ctx.currentTime;
    for (const {gain,name} of run.nodes) {
      if (!own(updates,name)) continue;
      gain.gain.cancelScheduledValues(t);
      gain.gain.setTargetAtTime(levels[name],t,.008);
    }
  }

  function state() {
    const routed=route ? route.status() : {output_id:null,left:1,right:2,peaks:[0,0]};
    const player={...routed,playing:!!intent,position:currentTime(),duration,
      inst:levels.inst,vocals:levels.vocals,backing:track && track.backing ? levels.backing : 0,
      has_backing:!!(track && track.backing),error:failure};
    const item=track && {id:songId,title:manifest.title,artist:manifest.artist,duration,
      shared:true,ready:true,keys:keys.slice(),harmony:tracks.some(t=>!!t.backing),
      cover:!!coverUrl,melody:!!manifest.melody,lyrics:!!lines.length,lyrics_revision:revision};
    return {songs:item?[item]:[],song:item?songId:null,key:track?track.key:0,mode:"stems",
      player,job:null,export:null,separation_model:"",pitch_engine:"演唱文件",
      message:[routeMessage,progress].filter(Boolean).join(" · ")};
  }
  async function request(url,options={}) {
    if (options.signal && options.signal.aborted) throw new DOMException("已取消","AbortError");
    const method=(options.method || "GET").toUpperCase();
    if (method==="GET") {
      if (url==="/api/state") {
        await coverReady;
        return state();
      }
      if (manifest && url==="/api/song/"+songId+"/lyrics") {
        return {version:1,revision,language:"auto",format:"txt",offset:0,warning:"",
          method:lines.length && lines[0].start!==null ? "source" : "plain",
          lines:lines.map(({text,start,end})=>({text,start,end})),text:lines.map(r=>r.text).join("\n")};
      }
      if (manifest && url==="/api/song/"+songId+"/melody" && manifest.melody) {
        return manifest.melody;
      }
    }
    if (method==="POST" && url==="/api/action") {
      if (!track) throw new Error(invalid);
      const body=typeof options.body==="string" ? JSON.parse(options.body) : options.body;
      switch (body && body.action) {
        case "play": play(); break;
        case "pause": pause(); break;
        case "seek": seek(body.seconds); break;
        case "pitch": pitch(body.semitones); break;
        case "mix": mix(body); break;
        default: throw new Error("这份离线演唱文件不支持此操作。");
      }
      return state();
    }
    throw new Error("离线演唱文件只读，无法执行此请求。");
  }

  window.addEventListener("pagehide",event=>{
    if (hidden) return;
    hidden=true;
    pause();
    loaded=decoding=null;
    const ctx=context;
    context=null;
    let result;
    try { result=route && route.close(); } catch (_) {}
    closing=Promise.resolve(result).catch(()=>{}).then(()=>{
      if (ctx && ctx.state!=="closed") return ctx.close();
    }).catch(()=>{}).finally(()=>{closing=null;});
    if (!event.persisted && coverUrl) {
      URL.revokeObjectURL(coverUrl);
      coverUrl="";
    }
  });
  window.addEventListener("pageshow",event=>{
    if (!event.persisted || !hidden) return;
    hidden=false;
    if (!coverUrl) coverReady=loadCover();
    // The same bound route will be prepared by the next explicit play only.
  });
  window.MingChangOffline=Object.freeze({
    request,
    get coverUrl() { return coverUrl; },
    position:currentTime,
    bindAudio() { if (route && !bound) { route.bind(); bound=true; } },
    renderRouting(peaks) { if (route) route.render(peaks); },
    loop:()=>repeat,
    toggleLoop() { repeat=!repeat; return repeat; }
  });
})();
