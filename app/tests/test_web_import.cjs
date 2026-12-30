"use strict";
// node app/tests/test_web_import.cjs  (Node.js 20+)
// Tests run in memory, with no HTTP listener, browser, uploaded files or real media.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const {File} = require("node:buffer");
const read = name => fs.readFileSync(path.resolve(__dirname,"../..",name),"utf8");
const html = read("web/index.html");
const transfer = read("web/transfer.js"), app = read("web/app.js");
const picker = html.match(/<input id="files"[^>]*accept="([^"]+)"/)[1];
const formats = read("app/audio.py").match(/^FORMATS\s*=\s*\{([^}]+)\}/m)[1];
const audio = [...formats.matchAll(/["'](\.\w+)["']\s*:/g)].map(m=>m[1]);
const shared = read("app/share_library.py").match(/^SUFFIXES\s*=\s*\(([^)]+)\)/m)[1].match(/\.\w+/g);
const expected = [...audio,...shared].sort();
const file = (name,type="")=>new File([new Uint8Array([1,2,3])],name,{type});

function make(accept=picker) {
  const handlers={}, requests=[];
  const node=()=>({
    value:"",textContent:"",hidden:false,disabled:false,open:false,children:[],dataset:{},
    setAttribute(k,v){this[k]=v},classList:{toggle(){},contains(){return false}},
    append(c){this.children.push(c)},add(c){this.append(c)},showModal(){this.open=true},
    close(){this.open=false},focus(){},click(){if(!this.disabled)return this.onclick?.()}
  });
  const nodes=new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(m=>[m[1],node()]));
  const get=name=>nodes.get(name);
  get("files").accept=accept;
  const doc={getElementById:get,documentElement:node(),createElement:node,addEventListener:(event,cb)=>handlers[event]=cb};
  let failure="interrupt";
  const fetch=async (url,options)=>{
    if(url==="/api/state")return new Promise(()=>{}); // no automatic polling side effects
    requests.push({url,options});
    if(failure==="interrupt")throw new TypeError("simulated network failure");
    if(failure==="http")return {ok:false,status:400,json:async()=>({error:"所选文件不包含音轨"})};
    if(failure==="badBody")return {ok:false,status:413,json:async()=>{throw new SyntaxError()}};
    return {ok:true,status:200,json:async()=>({song:null,songs:[],job:null,player:{playing:false}})};
  };
  const env=vm.createContext({fetch,document:doc,window:{addEventListener(){}},performance:{now:()=>0},
    AbortSignal,TextEncoder,Blob,File,requestAnimationFrame(){},setTimeout(){},clearTimeout(){},
    MelodyView:class{},LyricsView:class{
      static accepts(f){return /\.(txt|lrc|srt|vtt)$/i.test(f.name)}
      static tooLong(t){return t.length>200000}
    }});
  const run=source=>vm.runInContext(source,env);
  run(transfer);run(app);
  // Keep the real event handlers, request queue, form rendering and state checks.
  run("render=()=>transfer.sync(); state={song:null,songs:[],job:null,player:{playing:false}};online=true;render()");
  return {get,run,requests,setFailure:f=>failure=f,
    pick:f=>get("files").onchange({target:{files:[f],value:"chosen"}}),
    drop:f=>handlers.drop({dataTransfer:{files:[f]},preventDefault(){}})};
}
test("picker mirrors audio.FORMATS including MP4 and the two HTML suffixes",()=>{
  assert(audio.includes(".aif") && audio.includes(".wma"));
  assert.match(formats,/["']\.mp4["']\s*:\s*["']mov["']/);
  assert.deepEqual([...shared].sort(),[".htm",".html"]);
  assert.deepEqual(picker.split(",").sort(),expected);
  const legacy=make("audio/*,.mp3,.html,.htm");
  assert.deepEqual(legacy.get("files").accept.split(",").sort(),expected);
});
for(const route of ["pick","drop"]){
  test(route+" accepts the same allowed suffixes with arbitrary MIME and case",()=>{
    const ui=make();
    for(const suffix of expected){
      const f=file("计划 [1].v2"+suffix.toUpperCase(),suffix===".mp4"?"video/mp4":"application/octet-stream");
      ui[route](f);
      assert(ui.get("importDialog").open,suffix);
      assert.equal(ui.run("transfer.shared"),shared.includes(suffix));
      assert.equal(ui.run("transfer.file"),f);
      ui.get("importCancel").click();
    }
    assert.equal(ui.requests.length,0);
  });
  test(route+" rejects unsupported extensions before upload despite MIME",()=>{
    const ui=make();
    const bad=[".webm",".mka",".wv",".oga",".alac",".ac3",".caf",".m4b",".mp4.exe","", ".mp3."];
    for(const ext of bad){
      for(const mime of ["audio/mpeg","application/octet-stream"]){
        ui[route](file("示例"+ext,mime));
        assert(!ui.get("importDialog").open,ext);
        assert.match(ui.get("toast").textContent,/不支持/);
      }
    }
    assert.equal(ui.requests.length,0);
  });
}
for(const suffix of [".mp4",".htm"]){
  test(suffix+" interrupted upload keeps form and permits retry",async()=>{
    const ui=make(),g=ui.get;
    const f=file("测试 [1]&2"+suffix);
    ui.drop(f);
    if(suffix===".mp4"){
      g("prepareText").value="测试一\n测试二";g("prepareText").oninput();
      g("makeHarmony").checked=true;g("prepareLanguage").value="zh";
      g("prepareKeys").children.find(b=>Number(b.dataset.key)===-3).click();
    }
    const submit=()=>g("importConfirm").click();
    await submit();
    assert(g("importDialog").open);assert(!g("importConfirm").disabled);
    assert.equal(ui.run("transfer.file"),f);
    const req=ui.requests[0];
    assert.equal(req.url,(suffix===".mp4"?"/api/prepare":"/api/import")+"?name="+encodeURIComponent(f.name));
    assert.equal(req.options.headers["Content-Type"],"application/octet-stream");
    if(suffix===".mp4"){
      const bytes=Buffer.from(await req.options.body.arrayBuffer());
      const n=bytes.readUInt32BE(0);
      assert.deepEqual(JSON.parse(bytes.subarray(4,4+n).toString()),{harmony:true,melody:true,keys:[-3],
        lyrics:{text:"测试一\n测试二",language:"zh",format:"auto"}});
      assert.deepEqual([...bytes.subarray(4+n)],[1,2,3]);
      assert.equal(g("prepareText").value,"测试一\n测试二");
      assert.equal(g("prepareLanguage").value,"zh");assert(g("makeHarmony").checked);
    }else assert.equal(req.options.body,f);
    assert.match(g("importError").textContent,/上传.*文件/);
    ui.run("online=false;render()");assert(g("importConfirm").disabled);
    ui.run("online=true;render()");assert(!g("importConfirm").disabled);
    assert.equal(ui.run("transfer.file"),f);
    ui.setFailure("http");await submit();assert.equal(g("importError").textContent,"所选文件不包含音轨");
    ui.setFailure("badBody");await submit();assert.equal(g("importError").textContent,"播放器请求失败（413）");
    ui.setFailure("ok");await submit();assert(!g("importDialog").open);assert.equal(ui.requests.length,4);
  });
}
test("other request failures retain the original connection message",async()=>{
  const ui=make();
  await assert.rejects(ui.run("request('/api/action',{method:'POST',body:'{}'})"),/无法连接本地播放器/);
  await assert.rejects(ui.run("request('/api/song/demo/export',{method:'POST',body:'{}'})"),/无法连接本地播放器/);
  await assert.rejects(ui.run("request('/api/devices')"),/无法连接本地播放器/);
});
