"use strict";

const clamp = (v, min, max) => Math.min(max, Math.max(min, v));
function clock(seconds) {
  const whole = Math.max(0, Math.floor(seconds));
  return [Math.floor(whole / 60), whole % 60].map(n => String(n).padStart(2, "0")).join(":");
}

class MelodyView {
  constructor(plot, overview, phrase) {
    this.plot = plot;
    this.overview = overview;
    this.phrase = phrase;
    this.span = window.innerWidth >= 1100 ? 15 : 10;
    this.showNotes = this.showCurve = true;
    this.load();
    const observer = new ResizeObserver(() => this.redraw());
    observer.observe(plot);
    observer.observe(overview);
  }

  load(data) {
    this.notes = (data?.notes ?? []).filter(n => n.end > n.start && Number.isFinite(n.midi))
      .sort((a,b) => a.start-b.start);
    this.curve = (data?.curve ?? []).filter(([t,p]) => Number.isFinite(t) && Number.isFinite(p))
      .sort((a,b) => a[0]-b[0]);
    const intervals = this.curve.slice(1,1001).map(([t],i)=>t-this.curve[i][0])
      .filter(dt=>dt>0).sort((a,b)=>a-b);
    const hop = intervals[Math.floor(intervals.length/2)] || .01;
    this.maxGap = Math.min(.065,hop*1.6);
    this.hasData = this.notes.length + this.curve.length > 0;
    const pitches = [...this.notes.map(n => n.midi), ...this.curve.map(p => p[1])].sort((a,b) => a-b);
    const min = Math.floor(pitches[Math.floor(pitches.length * .01)] ?? 55);
    const max = Math.ceil(pitches[Math.floor(pitches.length * .99)] ?? 74);
    // Keep a stable pitch axis as the audio scrolls, with room to transpose.
    this.rows = Math.max(25, max - min + 11);
    this.top = Math.round((min + max + this.rows - 1) / 2);
    this.redraw();
  }

  redraw() {
    this.dirty = true;
    this.draw(this.time ?? 0, this.duration ?? 0, this.key ?? 0);
  }

  context(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const {width:w, height:h} = canvas.getBoundingClientRect();
    if (canvas.width !== Math.round(w*dpr)) canvas.width = Math.round(w*dpr);
    if (canvas.height !== Math.round(h*dpr)) canvas.height = Math.round(h*dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr,0,0,dpr,0,0);
    ctx.clearRect(0,0,w,h);
    return {ctx,w,h};
  }

  drawOverview(duration) {
    const {ctx,w,h} = this.context(this.overview);
    if (!duration || !this.hasData) return;
    ctx.fillStyle = "#637a70";
    const mark = (s,end,midi) => {
      const x = s/duration*w;
      const y = clamp((this.top-midi)/this.rows*h,0,h-2);
      ctx.fillRect(x,y,Math.max(1,(end-s)/duration*w),2);
    };
    if (this.notes.length) {
      this.notes.forEach(n => mark(n.start,n.end,n.midi));
    } else {
      this.curve.forEach(([t,p]) => mark(t,t,p));
    }
  }

  draw(time, duration, key) {
    if (!this.dirty && this.time === time && this.duration === duration && this.key === key) return;
    if (this.dirty || this.duration !== duration) this.drawOverview(duration);
    Object.assign(this,{time,duration,key,dirty:false});
    const {ctx,w,h} = this.context(this.plot);
    if (w < 1 || h < 1) return;
    const left = w < 545 ? 37 : 50;
    const ruler = 31;
    const width = w-left, height = h-ruler;
    const span = duration ? Math.min(duration,this.span) : this.span;
    const start = clamp(time-span*.24,0,Math.max(0,duration-span));
    const end = start+span;
    const scale = width/span, row = height/this.rows;
    const top = this.top + key - clamp(key,-3,3);
    const x = t => left+(t-start)*scale;
    const y = midi => ruler+(top-midi+.5)*row;
    this.left = left;
    this.scale = scale;
    this.start = start;
    const line = (x1,y1,x2,y2,color,lw=1) => {
      ctx.strokeStyle = color;
      ctx.lineWidth = lw;
      ctx.beginPath();
      ctx.moveTo(x1,y1);
      ctx.lineTo(x2,y2);
      ctx.stroke();
    };
    ctx.font = "12px Consolas, monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = "#202528";
    ctx.fillRect(0,0,left,h);
    ctx.fillRect(left,0,width,ruler);
    const names = ["C","","D","","E","F","","G","","A","","B"];
    for (let i=0; i<this.rows; ++i) {
      const midi = top-i;
      const name = names[(midi%12+12)%12];
      const yy = y(midi);
      if (!name) {
        ctx.fillStyle = "#181d20";
        ctx.fillRect(0,yy-row/2,left-10,row);
        ctx.fillStyle = "#14181b";
        ctx.fillRect(left,yy-row/2,width,row);
      }
      line(left,yy+row/2,w,yy+row/2,name==="C"?"#374143":"#23292c");
      if (name==="C" || name && (row >= 15 || row >= 8 && ["E","G"].includes(name))) {
        ctx.fillStyle = name==="C" ? "#e1e8e4" : "#8c989c";
        ctx.fillText(name+(Math.floor(midi/12)-1),left/2,yy);
      }
    }
    const step = [0.5,1,2,5,10].find(s => s*scale >= 57) ?? 15;
    const minor = step / 4;
    for (let i=Math.ceil(start/minor); i*minor<=end; ++i) {
      const xx = Math.round(x(i*minor))+.5;
      const major = i%4===0;
      line(xx,ruler-(major?7:4),xx,h,major?"#343c3f":"#22292c");
      if (major && xx <= w - 20) {
        ctx.fillStyle = "#a1adaf";
        const stamp = clock(i*minor) + (step < 1 ? i*minor%1 ? ".5" : ".0" : "");
        ctx.fillText(stamp,xx,13);
      }
    }
    line(left-.5,ruler,left-.5,h,"#374143");
    line(0,ruler-.5,w,ruler-.5,"#374143");
    this.phrase.hidden = true;
    if (!this.hasData || !duration) return;
    ctx.save();
    ctx.beginPath();
    ctx.rect(left,ruler,width,height);
    ctx.clip();
    const playX = x(time);
    const noteHeight = clamp(row*.83,4,18);
    let next = Infinity;
    for (const n of this.notes) {
      if (n.end < start) continue;
      if (n.end > time && next===Infinity) next = n.start;
      if (n.start > end) break;
      if (!this.showNotes) continue;
      const active = n.start <= time && n.end > time;
      ctx.fillStyle = active ? "#caffc8" : "#8ad79c";
      ctx.beginPath();
      ctx.roundRect(x(n.start),y(n.midi+key)-noteHeight/2,
        Math.max(2,(n.end-n.start)*scale-1),noteHeight,Math.min(5,noteHeight/2));
      ctx.fill();
    }
    if (this.showCurve && this.curve.length) {
      // Start near the viewport. Never interpolate across unvoiced spans.
      let a = 0, b = this.curve.length;
      while (a<b) {
        const mid = (a+b) >> 1;
        if (this.curve[mid][0]<start) a=mid+1;
        else b=mid;
      }
      ctx.beginPath();
      let prev = -Infinity;
      for (let index=Math.max(0,a-1); index<this.curve.length; index++) {
        const [t,p] = this.curve[index];
        if (t >= time) next=Math.min(next,t);
        if (t-prev > this.maxGap) ctx.moveTo(x(t),y(p+key));
        else ctx.lineTo(x(t),y(p+key));
        prev = t;
        if (t > end) break;
      }
      ctx.lineJoin = ctx.lineCap = "round";
      ctx.strokeStyle = "#1e241fce";
      ctx.lineWidth = row<10 ? 2.5 : 3.5;
      ctx.stroke();
      ctx.strokeStyle = "#ffb283";
      ctx.lineWidth = row<10 ? 1.5 : 2;
      ctx.stroke();
    }
    ctx.fillStyle = "#0d121573";
    ctx.fillRect(left,ruler,playX-left,height);
    ctx.restore();
    line(playX,ruler,playX,h,"#f8fef6",1.6);
    ctx.beginPath();
    ctx.moveTo(playX-6,ruler-7);
    ctx.lineTo(playX+6,ruler-7);
    ctx.lineTo(playX,ruler+2);
    ctx.fillStyle = "#f8fef6";
    ctx.fill();
    if (next > time+3 && next < duration) {
      this.phrase.hidden = false;
      this.phrase.textContent = "跳到下一句  " + clock(next) + " →";
      this.phraseTime = Math.max(0,next-.6);
    }
  }
}
