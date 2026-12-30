(() => {
  "use strict";

  const root = document.documentElement;
  if (root.classList.contains("offline") || window.MingChangOffline ||
      location.protocol==="file:" || document.getElementById("guideLaunch")) return;
  const header = document.querySelector("header");
  const brand = header?.querySelector("h1");
  if (!brand) return;

  const seen = "mingchang.guide.seen.v1";
  function remembered() {
    for (const store of ["localStorage","sessionStorage"]) {
      try { if (window[store].getItem(seen)==="1") return true; } catch {}
    }
    try { return history.state?.[seen]===true; } catch { return false; }
  }
  function remember() {
    for (const store of ["localStorage","sessionStorage"]) {
      try { window[store].setItem(seen,"1"); return; } catch {}
    }
    try {
      const state = history.state;
      if (state==null || Object.getPrototypeOf(state)===Object.prototype) {
        history.replaceState({...state,[seen]:true},"");
      }
    } catch { /* Storage can be disabled. The guide still works for this visit. */ }
  }
  function fromTray() {
    const url = new URL(location.href);
    if (!url.searchParams.getAll("guide").includes("1")) return false;
    url.searchParams.delete("guide");
    try { history.replaceState(history.state,"",url.href); } catch {}
    return true;
  }

  // Anchors are read-only. A second selector provides a smaller or always-visible
  // location when the full section is collapsed, empty or too tall for the window.
  const steps = [
    {
      name:"曲库", target:["#import","#library .section-bar"], side:"right",
      title:"先选一首歌",
      text:"点「导入」，或把一个音频文件拖进播放器。如果已经有演唱 HTML，选它后点「导入演唱文件」，就能直接使用里面的音轨和调号。",
      tip:"跟着亮框熟悉位置即可。引导期间不会导入或播放歌曲。"
    },
    {
      name:"制作伴奏", target:["#library .section-bar","#import"], side:"right",
      title:"一次准备好伴奏和歌词",
      text:"导入音频时，保留「分析旋律」，按需勾选「分离和声」和要预制的调号。把歌词按每行一句粘贴进去，或点「选择歌词」，留空也能继续。",
      tip:"点「开始分离」后看顶部进度。有歌词时会自动对齐原唱。"
    },
    {
      name:"播放输出", target:["#audio","#output"], side:"bottom",
      title:"让伴奏从正确的设备播放",
      text:"点「设置输出」或「音频设置」，再点「刷新设备」。在「播放输出」选 ASIO 声卡或 WASAPI 设备，左右声道选不同的通道，再点「应用设置」。",
      tip:"机架正在使用声卡时，请勿刷新设备。", warn:true
    },
    {
      name:"输入电平", target:["#input","#audio"], side:"bottom",
      title:"需要看人声电平时再开输入",
      text:"可保留「关闭输入」。想看电平，就在音频设置中选「输入设备」和「输入通道」，再点「应用设置」。使用 ASIO 时，输入输出要选同一设备。",
      tip:"输入只显示电平。要在耳机中听到自己，请在机架或声卡上设置监听。"
    },
    {
      name:"播放与调号", target:[".controls",".playback","#play"], side:"top",
      title:"播放，换到舒服的音高",
      text:"点播放键或按空格播放、暂停。拖进度条定位，左右方向键每次跳 5 秒。点调号可选降 6 到升 6 半音，绿点表示已经就绪。",
      tip:"普通歌曲可以制作新调号。演唱 HTML 只能切换文件中已有的调号。"
    },
    {
      name:"混音与导唱", target:[".mixer",".mix-bar","#original"], side:"top",
      title:"自己唱，忘词时听一句",
      text:"分离后可选「纯伴奏」，点轨道名开关声音，拖推子调音量。有和声时可选「伴奏+和声」，按 H 单独开关和声。",
      tip:"轻点「导唱」或按 G 切换原唱，长按可临时听原唱，松开恢复。"
    },
    {
      name:"定位练习", target:["#practice","#lyricsPanel","#lyricsPanel .section-bar","#lyricsShow",".melody .section-bar"], side:"left",
      title:"从想练的那一句开始",
      text:"在旋律图上点按或左右拖动定位，用加减号缩放。点带时间的歌词可以跳到那一句。手动浏览后，点「回到当前」继续跟随。",
      tip:"普通歌曲可点「本地对齐」补歌词，再用「校时」微调。收起后点「歌词」展开。"
    },
    {
      name:"离线跟唱", target:["#export",".current"], side:"right",
      title:"把一首歌带走",
      text:"选中已有伴奏的歌曲，点封面下的导出按钮。勾选想唱的调号，选 Opus（文件较小）或 FLAC（高保真），点「开始导出」。若未自动下载，点「下载演唱文件」。",
      tip:"只需分享这一个 HTML。双击即可用系统默认输出离线跟唱，无需启动主程序。"
    },
    {
      name:"再次打开", target:["#guideLaunch"], side:"bottom",
      title:"关掉网页后，去托盘找它",
      text:"关闭网页后，服务仍在运行。双击 Windows 任务栏托盘中的春虫鸣唱图标可重新打开。右键图标可查看 CPU 和内存占用、重看「新手引导」，或选择「停止服务并退出」。",
      tip:"随时点顶部「新手引导」重看。现在可以从「导入」开始了。"
    }
  ];

  const launch = document.createElement("button");
  launch.id = "guideLaunch";
  launch.type = "button";
  launch.setAttribute("aria-haspopup","dialog");
  launch.setAttribute("aria-controls","guideDialog");
  launch.innerHTML = '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1Zm0 0v14"/></svg>新手引导';
  brand.after(launch);
  header.classList.add("has-guide");

  const dialog = document.createElement("dialog");
  dialog.id = "guideDialog";
  dialog.setAttribute("aria-labelledby","guideTitle");
  dialog.setAttribute("aria-describedby","guideText guideTip");
  dialog.innerHTML = [
    '<div id="guideSpot" aria-hidden="true"></div>',
    '<div id="guideCard">',
      '<div class="tour-head">',
        '<span id="guideCount"></span><span id="guideTopic"></span>',
        '<button type="button" class="bare" id="guideClose" aria-label="关闭新手引导" title="关闭（Esc）"><svg class="icon" aria-hidden="true"><use href="#i-close"/></svg></button>',
      '</div>',
      '<div id="guideTrack" aria-hidden="true"></div>',
      '<div aria-live="polite" aria-atomic="true">',
        '<h2 id="guideTitle" tabindex="-1" autofocus></h2>',
        '<p id="guideText"></p><p id="guideTip"></p>',
      '</div>',
      '<div class="tour-actions">',
        '<button type="button" id="guideSkip">跳过</button>',
        '<button type="button" id="guidePrev" aria-keyshortcuts="ArrowLeft" title="上一步（←）">上一步</button>',
        '<button type="button" id="guideNext" aria-keyshortcuts="ArrowRight" class="primary">下一步</button>',
      '</div>',
    '</div>'
  ].join("");
  document.body.append(dialog);
  const el = id => dialog.querySelector("#guide"+id);
  const card = el("Card"), spot = el("Spot");
  const close = el("Close"), skip = el("Skip"), prev = el("Prev"), next = el("Next");
  const segments = steps.map(() => {
    const segment = document.createElement("i");
    el("Track").append(segment);
    return segment;
  });
  let step = 0, restore = null, frame = 0, shouldReveal = false;
  const margin = 12, gap = 16;
  const clamp = (x,min,max) => Math.max(min,Math.min(max,x));
  const px = n => Math.round(n)+"px";


  // Prefer an unobstructed panel beside the real control. On narrow screens the
  // library is last, and the sticky device bar can cover a scrolled-to control.
  function place(reveal) {
    if (!dialog.open) return;
    const w = dialog.clientWidth, h = dialog.clientHeight;
    const item = steps[step];
    // On desktop the library column can host the card without covering
    // either the score or the lyrics. Keep the usual width on narrow screens.
    const practice = item.target[0]==="#practice" && document.querySelector("#practice");
    const room = practice ? Math.floor(practice.getBoundingClientRect().left)-gap-margin : 0;
    card.style.width = room>=300 && room<388 ? px(room) : "";
    const cw = card.offsetWidth, ch = card.offsetHeight;
    function position(x,y) {
      card.style.left = px(clamp(x,margin,w-cw-margin));
      card.style.top = px(clamp(y,margin,h-ch-margin));
    }
    for (const selector of item.target) {
      const node = document.querySelector(selector);
      if (!node || node.hidden || getComputedStyle(node).visibility!=="visible") continue;
      let r = node.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      const inHeader = header.contains(node);
      const sticky = getComputedStyle(header).position==="sticky";
      const floor = sticky && !inHeader ? header.getBoundingClientRect().bottom : 0;
      const fitsSide = r.right+gap+cw<=w-margin || r.left-gap-cw>=margin;
      if (!fitsSide && r.height+gap+ch+margin>h) continue;

      if (reveal && !(sticky && inHeader)) {
        const visible = r.top>=floor && r.bottom<=h;
        const fitsVert = r.bottom+gap+ch<=h-margin || r.top-gap-ch>=margin;
        if (!visible || !(fitsSide || fitsVert)) {
          // A target near the start of the page cannot be scrolled any farther
          // down. Pin it below the sticky header and put its card underneath.
          const roomAbove = scrollY+r.top >= margin+ch+gap;
          const below = !roomAbove || (item.side==="bottom" && floor+2*margin+r.height+gap+ch<=h);
          const top = fitsSide || below ? floor+margin : Math.max(floor,h-r.height-margin);
          window.scrollTo({top:scrollY+r.top-top,left:scrollX,behavior:"instant"});
          r = node.getBoundingClientRect();
        }
      }
      if (r.bottom<=floor || r.top>=h || r.left>=w || r.right<=0) continue;
      const l = Math.max(3,r.left-5), t = Math.max(3,floor,r.top-5);
      const b = Math.min(h-3,r.bottom+5), end = Math.min(w-3,r.right+5);
      if (end-l<10 || b-t<10) continue;
      const x = (l+end-cw)/2, y = (t+b-ch)/2;
      const options = {
        right: r.right+gap+cw<=w-margin && [r.right+gap,y],
        left: r.left-gap-cw>=margin && [r.left-gap-cw,y],
        bottom: r.bottom+gap+ch<=h-margin && [x,r.bottom+gap],
        top: r.top-gap-ch>=margin && [x,r.top-gap-ch]
      };
      const pos = options[item.side] || options.bottom || options.top || options.right || options.left;
      if (!pos) continue;
      position(...pos);
      Object.assign(spot.style,{left:px(l),top:px(t),width:px(end-l),height:px(b-t)});
      spot.dataset.target = selector;
      dialog.classList.remove("unanchored");
      return;
    }
    dialog.classList.add("unanchored");
    delete spot.dataset.target;
    position((w-cw)/2,(h-ch)/2);
  }

  function schedule(reveal=false) {
    if (!dialog.open) return;
    shouldReveal ||= reveal;
    if (!frame) frame = requestAnimationFrame(() => {
      frame = 0;
      const requested = shouldReveal;
      shouldReveal = false;
      place(requested);
    });
  }

  function showStep(index) {
    step = index;
    const item = steps[step], last = step===steps.length-1;
    dialog.dataset.step = String(step+1);
    el("Count").textContent = (step+1)+" / "+steps.length;
    el("Topic").textContent = "新手引导 · "+item.name;
    el("Title").textContent = item.title;
    el("Text").textContent = item.text;
    el("Tip").textContent = item.tip;
    el("Tip").classList.toggle("warning",!!item.warn);
    segments.forEach((seg,i) => seg.classList.toggle("filled",i<=step));
    const needsFocus = (document.activeElement===prev && !step) || (document.activeElement===skip && last);
    skip.hidden = last;
    prev.disabled = !step;
    next.textContent = last ? "完成" : "下一步";
    if (needsFocus) next.focus({preventScroll:true});
    card.scrollTop = 0;
    place(true);
  }

  const layout = window.ResizeObserver && new ResizeObserver(() => schedule(true));
  function openGuide() {
    if (dialog.open || document.querySelector("dialog[open]")) return;
    restore = {x:scrollX,y:scrollY,focus:document.activeElement};
    showStep(0);
    dialog.showModal();
    place(true);
    if (layout) {
      for (const node of [header,card,document.body,document.querySelector("#practice"),document.querySelector(".current")]) {
        if (node) layout.observe(node);
      }
    }
  }
  function finish() {
    if (!dialog.open) return;
    layout?.disconnect();
    if (frame) cancelAnimationFrame(frame);
    frame = 0;
    shouldReveal = false;
    remember();
    dialog.close();
    const prior = restore.focus;
    if (prior?.isConnected && prior!==document.body && !prior.disabled) {
      prior.focus({preventScroll:true});
    }
    window.scrollTo({left:restore.x,top:restore.y,behavior:"instant"});
    restore = null;
  }
  launch.onclick = openGuide;
  close.onclick = skip.onclick = finish;
  prev.onclick = () => { if (step>0) showStep(step-1); };
  next.onclick = () => step===steps.length-1 ? finish() : showStep(step+1);
  dialog.oncancel = e => { e.preventDefault(); finish(); };

  // showModal makes the rest of the document inert. The player also listens on
  // document itself, so contain shortcuts and file drops before they reach it.
  launch.onpointerdown = dialog.onpointerdown = e => e.stopPropagation();
  window.addEventListener("keydown",e => {
    if (!dialog.open) return;
    e.stopPropagation();
    if (e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return;
    if (e.key==="Escape") {
      e.preventDefault();
      finish();
    } else if (e.key==="ArrowLeft" || e.key==="ArrowRight") {
      e.preventDefault();
      const dest = step+(e.key==="ArrowRight" ? 1 : -1);
      if (!e.repeat && dest>=0 && dest<steps.length) showStep(dest);
    } else if (e.key==="Tab") {
      const buttons = [close,skip,prev,next].filter(b => !b.hidden && !b.disabled);
      const idx = buttons.indexOf(document.activeElement);
      if (idx===-1 || (e.shiftKey ? idx===0 : idx===buttons.length-1)) {
        e.preventDefault();
        buttons[e.shiftKey ? buttons.length-1 : 0].focus();
      }
    } else if ((e.key==="Enter" || e.key===" ") && e.target.tagName!=="BUTTON") {
      e.preventDefault();
      if (!e.repeat) next.click();
    }
  },true);
  for (const type of ["dragover","drop"]) {
    window.addEventListener(type,e => {
      if (!dialog.open) return;
      e.stopPropagation();
      e.preventDefault();
      if (type==="dragover" && e.dataTransfer) e.dataTransfer.dropEffect = "none";
    },true);
  }
  for (const type of ["wheel","touchmove"]) {
    dialog.addEventListener(type,e => {
      if (!card.contains(e.target) && !e.ctrlKey && !(e.touches?.length>1)) e.preventDefault();
    },{passive:false});
  }
  window.addEventListener("scroll",() => schedule(),true);
  window.addEventListener("resize",() => schedule(true));
  if (fromTray() || !remembered()) openGuide();
})();
