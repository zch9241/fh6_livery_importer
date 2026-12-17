"use strict";

const byId = id => document.getElementById(id);
const cardSource = window.frameElement?.previewSource;
const api = "api/preview-3d";
let game = "", lastFile = "", pickingGame = false;
let library, current, pending, drag, frame;
let quality = {lod: 0, scale: 2};
const partNames = {2: "车身", 9: "尾翼", 34: "前保险杠", 35: "后保险杠", 36: "引擎盖", 37: "车侧部件", 40: "座椅", 41: "防滚架"};

function element(tag, text, classes) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (classes) node.className = classes;
  return node;
}

function post(url, body, options) {
  return MaterialUI.request(url, {method:"POST", headers: {"Content-Type":"application/json"},
    body: JSON.stringify(body), ...options});
}

function errorAt(id, title, error, retry, lower) {
  const box = byId(id);
  box.hidden = !error;
  box.replaceChildren();
  if (!error) return;
  if (id === "message") leaveLargeView();
  box.append(MaterialUI.errorNotice(title, error));
  if (retry) {
    const actions = element("div", null, "ui-action-row");
    const button = element("button", "重试", "border ui-action compact");
    button.onclick = retry;
    actions.append(button);
    if (lower) {
      const reduce = element("button", "降低画质重试", "tonal ui-action compact");
      reduce.onclick = lower;
      actions.append(reduce);
    }
    box.append(actions);
  }
}

function setGame(path) {
  game = path;
  if (cardSource) return;
  byId("detected").textContent = path ? "已找到 FH6 游戏资源" : "请先选择 FH6 游戏目录。";
}

async function initialize() {
  try {
    const result = await MaterialUI.readJSON(await MaterialUI.request(api));
    if (!game) setGame(result.game);
    for (const save of result.saves) {
      const item = new Option(save.copy ? "存档副本" : "游戏存档", save.path);
      item.dataset.copy = String(save.copy);
      byId("saves").append(item);
    }
    if (result.saves.length === 1 && !byId("save").value) {
      byId("save").value = result.saves[0].path;
      byId("copy").checked = result.saves[0].copy;
    }
  } catch (error) {
    byId("detected").textContent = "";
    errorAt("message", "游戏目录查找失败", error);
  }
}

for (const button of document.querySelectorAll("dialog .close")) {
  button.onclick = () => button.closest("dialog").close();
}
for (const button of document.querySelectorAll("[data-browse]")) {
  button.onclick = async () => {
    const input = byId(button.dataset.browse);
    const folder = pickingGame || input.id === "save";
    const report = input.id === "save" ? "save-error" : "path-error";
    button.disabled = true;
    try {
      const {path} = await MaterialUI.readJSON(await post("api/pick", {
        kind: folder ? "directory" : "livery", initial: input.value,
      }));
      if (path) {
        input.value = path;
        input.dispatchEvent(new Event("input"));
        errorAt(report);
      }
    } catch (error) {
      errorAt(report, "无法打开选择器", error);
    } finally {
      button.disabled = false;
      input.focus();
    }
  };
}

function choosePath(folder) {
  pickingGame = folder;
  byId("path-title").textContent = folder ? "选择游戏目录" : "打开涂装文件";
  byId("path-label").textContent = folder ? "FH6 安装目录" : "涂装文件路径";
  byId("path-hint").textContent = folder ? "选择包含 media 的目录。此设置只在本页生效。"
    : "选择解包后的 C_livery 文件，或以 .C_livery 结尾的文件。";
  byId("path").value = folder ? game : lastFile;
  byId("accept-path").textContent = folder ? "使用此目录" : "预览";
  errorAt("path-error");
  byId("path-dialog").showModal();
  byId("path").focus();
  byId("path").select();
}

byId("choose-file").onclick = () => choosePath(false);
byId("choose-game").onclick = () => choosePath(true);
byId("path-form").onsubmit = async event => {
  event.preventDefault();
  const value = byId("path").value.trim().replace(/^"|"$/g,"");
  if (!pickingGame) {
    lastFile = value;
    byId("path-dialog").close();
    load({file: value});
    return;
  }
  byId("accept-path").disabled = true;
  try {
    const result = await MaterialUI.readJSON(await post(api + "/game", {game:value}));
    if (!byId("path-dialog").open || !pickingGame) return;
    setGame(result.game);
    byId("path-dialog").close();
    errorAt("message");
    if (current) load(current.source, quality, current.parts, current.sequence, current.camera);
    else if (cardSource) load(cardSource);
  } catch (error) {
    errorAt("path-error", "游戏目录不可用", error);
  } finally {
    byId("accept-path").disabled = false;
  }
};

function resetList() {
  library = null;
  byId("items").replaceChildren();
  byId("count").textContent = "";
  byId("filter").hidden = true;
  errorAt("save-error");
}

byId("choose-save").onclick = () => {
  byId("save-dialog").showModal();
  if (library?.entries.length) {
    showMatches();
    byId("search").focus();
  }
};
byId("save").oninput = () => {
  const item = [...byId("saves").options].find(o => o.value === byId("save").value);
  if (item) byId("copy").checked = item.dataset.copy === "true";
  resetList();
};
byId("copy").onchange = resetList;
byId("directory-form").onsubmit = async event => {
  event.preventDefault();
  resetList();
  const source = {save:byId("save").value.trim(), copy:byId("copy").checked};
  byId("read").disabled = true;
  byId("count").textContent = "正在读取涂装列表…";
  try {
    const {entries, revision} = await MaterialUI.readJSON(await post(api + "/list",source));
    if (source.save !== byId("save").value.trim() || source.copy !== byId("copy").checked) return;
    library = {source:{...source,revision},entries};
    byId("filter").hidden = !entries.length;
    byId("search").value = "";
    showMatches();
    if (entries.length && byId("save-dialog").open) byId("search").focus();
  } catch (error) {
    byId("count").textContent = "";
    errorAt("save-error", "存档读取失败", error);
  } finally {
    byId("read").disabled = false;
  }
};

function showMatches() {
  if (!library) return;
  const query = byId("search").value.trim().toLowerCase();
  const found = library.entries.filter(entry => [entry.title,entry.author,entry.carid]
    .some(value => String(value).toLowerCase().includes(query)));
  const list = byId("items");
  const fragment = document.createDocumentFragment();
  const {source} = library;
  for (const [index, entry] of found.entries()) {
    const li = element("li");
    const button = element("button", null, "ui-action");
    if (current?.source.key === entry.key && current.source.revision === source.revision) {
      button.setAttribute("aria-current", "true");
    }
    button.append(element("strong",entry.title),element("span",entry.author || "作者未知","muted"),
      element("span","车辆 ID " + entry.carid,"muted"));
    button.onclick = () => {
      byId("save-dialog").close();
      load({...source,key:entry.key},quality,{}, {found,index});
    };
    li.append(button);
    fragment.append(li);
  }
  list.replaceChildren(fragment);
  list.scrollTop = 0;
  byId("count").textContent = found.length ? `找到 ${found.length} 份涂装`
    : library.entries.length ? "无匹配涂装" : "没有可读取的普通涂装";
}
byId("search").oninput = showMatches;

function change(delta) {
  if (!current?.sequence || pending) return;
  const {found,index} = current.sequence;
  const entry = found[index + delta];
  if (!entry) return;
  load({...current.source,key:entry.key},quality,{}, {found,index:index + delta},current.camera);
}
byId("prev").onclick = () => change(-1);
byId("next").onclick = () => change(1);

function cancel() {
  if (!pending) return;
  const old = pending;
  pending = null;
  old.controller.abort();
  old.renderer?.dispose();
  if (old.fetching) post(api + "/cancel", {id:old.id}, {keepalive:true}).catch(() => {});
  update();
}

function clear() {
  cancel();
  leaveLargeView();
  current?.renderer.dispose();
  current = null;
  byId("scene").replaceChildren();
  errorAt("message");
  update();
}

function update() {
  if (cardSource) {
    const target = current ? byId("options").parentElement : byId("empty");
    target.prepend(byId("choose-game"));
  }
  byId("empty").hidden = Boolean(current || pending);
  byId("pending").hidden = !pending;
  byId("viewport").setAttribute("aria-busy",String(Boolean(pending)));
  byId("current").hidden = byId("controls").hidden = !current;
  byId("options").disabled = Boolean(pending);
  byId("sequence").hidden = !current?.sequence || current.sequence.found.length < 2 || pending != null;
  byId("stats").replaceChildren();
  const tires = byId("tires");
  tires.replaceChildren();
  tires.hidden = true;
  const warnings = byId("warnings");
  warnings.replaceChildren();
  warnings.hidden = true;
  if (!current) return;
  const {sequence,packet,scene} = current;
  const {model,art} = packet;
  if (sequence) {
    byId("index").textContent = `${sequence.index + 1} / ${sequence.found.length}`;
    byId("prev").disabled = sequence.index === 0;
    byId("next").disabled = sequence.index === sequence.found.length - 1;
  }
  byId("title").textContent = packet.title;
  byId("car").textContent = model.code.replaceAll("_"," ").toUpperCase();
  byId("ordinal").textContent = "车辆 ID " + packet.carid;
  if (model.tires) {
    tires.append(element("span","原厂前轮 " + model.tires.front), element("span","原厂后轮 " + model.tires.rear));
    tires.hidden = false;
  }
  const [w,h] = art.size.map(n => n * quality.scale);
  for (const value of [`${art.drawn.toLocaleString()} 层纹饰`,`${model.triangles.toLocaleString()} 个三角形`,
    `${w} × ${h}`,`MSAA ${scene.samples}×`]) byId("stats").append(element("span", value));
  const problems = [...model.warnings];
  if (art.drawn !== art.total) problems.push(`有 ${art.total-art.drawn} 层纹饰未绘制。`);
  if (model.missing.length) problems.push(`缺少 ${model.missing.length} 个部件。`);
  for (const warning of problems) warnings.append(element("p",warning));
  const missing = [...art.missing.map(k => "纹饰 ID " + k), ...art.absent, ...model.missing];
  if (missing.length) warnings.append(MaterialUI.errorDetails("缺少的资源", missing.join("\n")));
  warnings.hidden = !problems.length;
}

async function load(source, settings=quality, parts={}, sequence=null, camera=null, reuse=null) {
  cancel();
  errorAt("message");
  const request = pending = {controller:new AbortController(),id:crypto.randomUUID()};
  const {signal} = request.controller;
  byId("loading").textContent = "正在读取涂装和车辆模型…";
  update();
  byId("cancel").focus({preventScroll:true});
  try {
    let packet = reuse;
    if (!packet) {
      request.fetching = true;
      const response = await post(api + "/load", {...source,game,parts,lod:settings.lod,id:request.id},{signal});
      if (!response.ok) await MaterialUI.readJSON(response);
      packet = LiveryRenderer.decode(await response.arrayBuffer());
      request.fetching = false;
    }
    signal.throwIfAborted();
    byId("loading").textContent = "正在合成纹饰…";
    const canvas = element("canvas");
    canvas.tabIndex = 0;
    canvas.setAttribute("aria-label","车辆预览，可用方向键旋转");
    canvas.setAttribute("aria-describedby","gesture");
    const renderer = request.renderer = LiveryRenderer.create(canvas);
    const scene = await renderer.load(packet, settings.scale, signal);
    signal.throwIfAborted();
    current?.renderer.dispose();
    quality = settings;
    current = {source,sequence,packet,renderer,scene,canvas,camera:camera || defaultView(),parts};
    byId("scene").replaceChildren(canvas);
    canvas.addEventListener("webglcontextlost", () => {
      if (current?.canvas !== canvas) return;
      clear();
      errorAt("message","3D 预览已中断",new Error("显卡连接已中断，请重新加载。"),
        () => load(source,settings,parts,sequence));
    });
    pending = null;
    update();
    redraw();
    if (!document.querySelector("dialog[open]")) canvas.focus({preventScroll:true});
  } catch (error) {
    if (signal.aborted) return;
    pending = null;
    request.renderer?.dispose();
    update();
    const lower = (request.renderer || /降低|模型精度/.test(error.message)) && (settings.lod < 2 || settings.scale > 1);
    errorAt("message","3D 预览失败",error,() => load(source,settings,parts,sequence,camera),
      lower ? () => load(source,{lod:2,scale:1},parts,sequence,camera) : null);
  }
}

byId("clear").onclick = clear;
byId("cancel").onclick = () => {
  cancel();
  if (cardSource && !current) window.frameElement.closest("dialog").close();
};
window.addEventListener("pagehide",clear);

byId("options").onclick = () => {
  byId("lod").value = quality.lod;
  byId("scale").value = quality.scale;
  const {kits,selected} = current.packet.model;
  const box = byId("parts");
  box.replaceChildren();
  for (const [key,choices] of Object.entries(kits)) {
    const label = element("label",partNames[key] || "部件 " + key);
    const select = element("select");
    select.name = key;
    let number = 0;
    for (const choice of choices) {
      select.add(new Option(choice.stock ? "原厂" : `方案 ${++number}（等级 ${choice.level}）`,choice.key));
    }
    select.value = selected[key];
    label.append(select);
    box.append(label);
  }
  byId("quality").showModal();
};
byId("quality-form").onsubmit = event => {
  event.preventDefault();
  byId("quality").close();
  const settings = {scale:Number(byId("scale").value),lod:Number(byId("lod").value)};
  const parts = Object.fromEntries([...byId("parts").querySelectorAll("select")].map(s => [s.name,Number(s.value)]));
  const reuse = settings.lod === quality.lod &&
    Object.entries(parts).every(([key,id]) => current.packet.model.selected[key] === id);
  if (reuse && settings.scale === quality.scale) return;
  load(current.source,settings,parts,current.sequence,current.camera,reuse ? current.packet : null);
};

function defaultView() { return {yaw:-.91,pitch:.2,zoom:1,pan:[0,0]}; }
function redraw() {
  if (!current || frame) return;
  frame = requestAnimationFrame(() => {
    frame = null;
    if (!current) return;
    const {canvas,scene,camera} = current;
    const ratio = Math.min(devicePixelRatio,2,4096/Math.max(canvas.clientWidth,canvas.clientHeight));
    const w = Math.max(1,Math.round(canvas.clientWidth*ratio)), h = Math.max(1,Math.round(canvas.clientHeight*ratio));
    if (canvas.width !== w || canvas.height !== h) { canvas.width=w; canvas.height=h; }
    const light = getComputedStyle(document.body).colorScheme;
    const dark = light === "dark" || (light.includes(" ") && matchMedia("(prefers-color-scheme: dark)").matches);
    scene.draw({...camera,backdrop:dark ? [.17,.18,.2] : [.91,.92,.94]});
  });
}
const viewport = byId("viewport");
new ResizeObserver(redraw).observe(viewport);
new MutationObserver(redraw).observe(document.documentElement, {attributes:true,attributeFilter:["style"]});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change",redraw);
function reset() {
  if (!current) return;
  current.camera = defaultView();
  redraw();
}
function zoom(factor) {
  if (!current) return;
  current.camera.zoom = Math.max(.35,Math.min(8,current.camera.zoom*factor));
  redraw();
}
function move(dx, dy, pan) {
  if (!current) return;
  const camera = current.camera;
  if (pan) {
    camera.pan[0] += dx*2 / viewport.clientWidth;
    camera.pan[1] -= dy*2 / viewport.clientHeight;
  } else {
    camera.yaw -= dx*.007;
    camera.pitch = Math.max(-1.55,Math.min(1.55,camera.pitch+dy*.007));
  }
  redraw();
}
byId("reset").onclick = reset;
byId("help").onclick = () => byId("keys").showModal();
byId("larger").onclick = () => zoom(1.2);
byId("smaller").onclick = () => zoom(1/1.2);
const studio = document.querySelector(".studio");
function syncLargeView() {
  const expanded = studio.classList.contains("expanded");
  byId("fullscreen").textContent = document.fullscreenElement ? "退出全屏" : expanded ? "还原窗口" : "全屏";
  current?.canvas.focus({preventScroll:true});
}
function leaveLargeView() {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  if (studio.classList.contains("expanded")) {
    studio.classList.remove("expanded");
    syncLargeView();
  }
}
byId("fullscreen").onclick = async () => {
  if (document.fullscreenElement || studio.classList.contains("expanded")) return leaveLargeView();
  try {
    await studio.requestFullscreen();
  } catch {
    // Embedded browsers and window managers may deny native fullscreen.
    if (!current) return;
    studio.classList.add("expanded");
    syncLargeView();
  }
};
document.addEventListener("fullscreenchange",syncLargeView);
document.addEventListener("keydown",event => {
  if (event.key !== "Escape" || document.querySelector("dialog[open]") || document.fullscreenElement) return;
  if (studio.classList.contains("expanded")) leaveLargeView();
  else if (cardSource) {
    event.preventDefault();
    window.frameElement.closest("dialog").close();
  }
});
viewport.addEventListener("pointerdown",event => {
  if (event.target !== current?.canvas) return;
  viewport.setPointerCapture(event.pointerId);
  drag = {id:event.pointerId,x:event.clientX,y:event.clientY,pan:event.button !== 0 || event.shiftKey};
});
viewport.addEventListener("pointermove",event => {
  if (event.pointerId !== drag?.id) return;
  move(event.clientX-drag.x,event.clientY-drag.y,drag.pan);
  drag.x=event.clientX;
  drag.y=event.clientY;
});
viewport.addEventListener("lostpointercapture",() => { drag=null; });
viewport.addEventListener("contextmenu",event => { if (current) event.preventDefault(); });
viewport.addEventListener("wheel",event => {
  if (!current || pending || event.ctrlKey) return;
  event.preventDefault();
  zoom(Math.exp(-Math.sign(event.deltaY)*.12));
},{passive:false});
viewport.addEventListener("keydown",event => {
  if (event.ctrlKey || event.altKey || event.metaKey || event.target !== current?.canvas) return;
  const key = event.key;
  const arrows = {ArrowLeft:[-18,0],ArrowRight:[18,0],ArrowUp:[0,-18],ArrowDown:[0,18]};
  if (Object.hasOwn(arrows,key)) move(...arrows[key],event.shiftKey);
  else if (key === "Home") reset();
  else if (key === "+" || key === "=") zoom(1.2);
  else if (key === "-") zoom(1/1.2);
  else if (key === "PageUp" || key === "PageDown") change(key === "PageUp" ? -1 : 1);
  else return;
  event.preventDefault();
});
if (cardSource) {
  for (const node of document.querySelectorAll("[data-standalone]")) node.hidden = true;
  byId("empty").replaceChildren();
  byId("choose-game").classList.add("compact");
  load(cardSource);
} else {
  initialize();
}
