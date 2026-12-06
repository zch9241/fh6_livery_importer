"use strict";

const byId = id => document.getElementById(id);
const fields = ["全部字段", "车辆 ID", "车型", "涂装名", "作者"];
let view, entries, positions, selected, origin, target, session;
let capture = false;
let waitingEnd = false;
let routeProblem = "";
let busy = false;
let stale = false;
let searchVersion = 0;
let resultKeys = [];
let selectionTimer;
let checkPending = false;

function node(tag, content, classes) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (classes) element.className = classes;
  return element;
}

function icon(name) {
  const glyph = node("i", name, "ic");
  glyph.setAttribute("aria-hidden", "true");
  return glyph;
}

async function request(action, values = {}, route = "api/navigator") {
  const response = await MaterialUI.request(route, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action, page: view?.page, revision: view?.revision, session, ...values}),
  });
  return MaterialUI.readJSON(response);
}

function notice(message = "") {
  byId("notice").textContent = message;
}

function applyStatus(status) {
  byId("status").classList.toggle("clear", status.writable);
  byId("status-icon").textContent = status.writable ? "check_circle" : "lock";
  byId("status-title").textContent = status.writable ? "存档写入条件已满足" : "存档只读";
  byId("reason").textContent = status.reason;
  byId("dialog-reason").textContent = status.reason;
}

function updateControls() {
  byId("first").setAttribute("aria-pressed", String(origin === "first"));
  byId("selected").setAttribute("aria-pressed", String(Boolean(origin && origin !== "first")));
  const unavailable = busy || stale || !view?.columns;
  const calibration = view?.calibration;
  byId("first").disabled = unavailable || capture;
  byId("selected").disabled = unavailable || capture || !selected;
  byId("target").disabled = unavailable || capture || !selected || !origin;
  const navigating = Boolean(session) && !capture;
  byId("confirm").disabled = unavailable || !navigating || !waitingEnd || Boolean(routeProblem);
  byId("reset").disabled = busy || capture || (!origin && !navigating) || (navigating && (unavailable || Boolean(routeProblem)));
  byId("reset").dataset.help = navigating ? "从起点重新计数并保留目标，也可按 F2。" : "清除已选起点，重新设置导航。";
  byId("stop").disabled = busy || !navigating;
  byId("direction").disabled = unavailable || !selected || capture || Boolean(calibration?.direction || calibration?.error);
  byId("wheel").disabled = unavailable || !selected || capture || !calibration?.direction || calibration.ready;
  byId("record").disabled = unavailable || !selected || !capture;
  byId("abandon").disabled = busy || !capture;
  byId("reset-calibration").disabled = busy || !view;
  for (const id of ["auto", "game", "copy", "refresh"]) byId(id).disabled = busy;
}

function drawCalibration() {
  const {ready, direction, measurements, retry, samples, error} = view.calibration;
  byId("calibration-status").textContent = error ? `校准记录不可读，可重置后重新校准。${error}` :
    !direction ? "首次使用请先校准。选中游戏里当前列的涂装，点「开始定向」，切回游戏向下滚动。" :
    retry ? "两次测量结果不同，请重新测量两次。" :
    ready ? `校准已完成 · ${samples.at(-1).ratio} 列/格` :
    `方向已确认 · 已测量 ${measurements}/2 次。选中游戏当前列，然后开始滚轮测量。`;
  byId("records-empty").hidden = samples.length > 0;
  byId("records-table").hidden = !samples.length;
  byId("measurements").replaceChildren(...samples.map(sample => {
    const row = node("tr");
    row.append(node("td", sample.kind === "direction" ? "定向" : "滚轮测量"),
      node("td", `${sample.start_column} → ${sample.end_column}`),
      node("td", `${sample.notches > 0 ? "↑" : "↓"} ${Math.abs(sample.notches)}`), node("td", sample.ratio));
    row.title = `${sample.start_key} → ${sample.end_key}`;
    return row;
  }));
}

function position(entry) {
  return `第 ${entry.column} 列 · ${entry.row === 1 ? "上排" : "下排"}`;
}

function readout(title, detail) {
  if (byId("overlay-title").textContent !== title) byId("overlay-title").textContent = title;
  if (byId("overlay-text").textContent !== detail) byId("overlay-text").textContent = detail;
}

function clearNavigation(message = "") {
  origin = target = session = undefined;
  capture = waitingEnd = false;
  routeProblem = "";
  byId("route").textContent = message;
  readout("等待选择起点", "从首列开始，或在左侧选中当前列的一份涂装。");
}

function hideHover() {
  clearTimeout(selectionTimer);
  byId("hover-image").hidePopover();
}

function imageFor(entry, classes) {
  const placeholder = node("span", undefined, classes);
  placeholder.setAttribute("aria-label", "无缩略图");
  placeholder.append(icon("image"));
  if (!entry.thumbnail) return placeholder;
  const path = "api/navigator/thumbnail?" + new URLSearchParams({
    page: view.page, key: entry.key, revision: view.revision,
  });
  const image = new Image();
  image.loading = "lazy";
  image.alt = "";
  const button = node("button", undefined, classes);
  button.setAttribute("aria-label", `查看 ${entry.name} 的大图`);
  button.setAttribute("aria-haspopup", "dialog");
  button.dataset.help = "悬停预览，点击放大。查看图片会保留当前选择。";
  button.append(image);
  image.addEventListener("error", () => button.replaceWith(placeholder), {once: true});
  image.src = path;
  const caption = [entry.author, entry.game_date?.replaceAll("-", "/"), position(entry)].filter(Boolean).join(" · ");
  button.addEventListener("pointerenter", event => {
    if (event.pointerType !== "mouse") return;
    hideHover();
    selectionTimer = setTimeout(() => {
      if (!button.isConnected || !button.matches(":hover") || byId("image-dialog").open) return;
      const hover = byId("hover-image");
      const preview = image.cloneNode();
      preview.loading = "eager";
      hover.replaceChildren(preview, node("p", [entry.name, caption].join(" · "), "image-caption"));
      hover.showPopover();
      const rect = button.getBoundingClientRect();
      const left = rect.right + 12 + hover.offsetWidth <= innerWidth ? rect.right + 12 : rect.left - 12 - hover.offsetWidth;
      hover.style.left = Math.max(6, Math.min(left, innerWidth - hover.offsetWidth - 6)) + "px";
      hover.style.top = Math.max(6, Math.min(rect.top, innerHeight - hover.offsetHeight - 6)) + "px";
    }, 300);
  });
  button.addEventListener("pointerleave", hideHover);
  button.addEventListener("click", () => {
    hideHover();
    byId("image-title").textContent = entry.name;
    byId("image-caption").textContent = caption;
    byId("full-image").src = path;
    byId("full-image").alt = entry.name;
    byId("image-dialog").showModal();
  });
  return button;
}

function profile(entry) {
  const panel = node("aside", undefined, "profile");
  const cover = node("div", undefined, "cover");
  cover.append(icon("image"));
  const stats = node("dl");
  for (const label of ["下载", "点赞数"]) stats.append(node("dt", label), node("dd", "–"));
  panel.append(cover, node("strong", entry.author || "作者未填写"), stats,
    node("div", "热门度", "stars"), node("div", "☆☆☆☆☆"));
  return panel;
}

function drawNeighbours() {
  const gallery = byId("neighbours");
  const entry = entries?.get(selected) || entries?.get(target) || view?.entries[0];
  gallery.replaceChildren();
  byId("place").hidden = !entry;
  byId("gallery-title").textContent = selected ? "所选涂装位置" : target ? "目标涂装附近" : "邻近涂装";
  byId("gallery-hint").textContent = selected || target ? "按游戏顺序排列，亮色边框标出当前查看的涂装。" :
    "选中左侧结果，即可对照这份涂装周围的两排。";
  if (!entry) {
    gallery.append(node("p", "当前存档没有涂装。", "empty"));
    return;
  }
  byId("place").textContent = position(entry);
  for (let col = Math.max(1, entry.column - 2); col <= Math.min(view.columns, entry.column + 2); col++) {
    if (col === entry.column) gallery.append(profile(entry));
    const stack = node("div", undefined, "gcol");
    for (const row of [1, 2]) {
      const item = positions.get(col * 2 + row);
      if (!item) continue;
      const card = node("div", undefined, item === entry ? "tile active" : "tile");
      const heading = node("div");
      heading.append(node("strong", item.name), node("span", item.author, "author"));
      card.append(heading, imageFor(item, "cover"), node("time", item.game_date?.replaceAll("-", "/") || "日期未知"));
      card.title = `${item.name} · ${position(item)}`;
      stack.append(card);
    }
    gallery.append(stack);
  }
  revealActiveTile();
}

function revealActiveTile() {
  const card = byId("neighbours").querySelector(".active");
  if (!card) return;
  const box = card.getBoundingClientRect();
  const viewport = byId("viewport");
  const scrolling = viewport.getBoundingClientRect();
  if (box.right > scrolling.right - 8) viewport.scrollLeft += box.right - scrolling.right + 8;
  if (box.left < scrolling.left + 8) viewport.scrollLeft += box.left - scrolling.left - 8;
}

const resultsDialog = byId("results-dialog");

function selectResult(key) {
  const list = byId("results");
  list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
  const button = list.querySelector(`[data-key="${CSS.escape(key)}"]`);
  button.setAttribute("aria-pressed", "true");
  selected = key;
  if (resultsDialog.open) {
    resultsDialog.close();
    const row = button.closest(".result").getBoundingClientRect();
    const bounds = list.getBoundingClientRect();
    if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom;
    else if (row.top < bounds.top) list.scrollTop += row.top - bounds.top;
  }
  drawNeighbours();
  updateControls();
}

function displayResults(list, detailed) {
  const fragment = document.createDocumentFragment();
  for (const key of resultKeys) {
    const entry = entries.get(key);
    const row = node("div", undefined, "result");
    const button = node("button", undefined, "select-entry");
    button.dataset.key = key;
    button.setAttribute("aria-pressed", String(key === selected));
    button.dataset.help = "选中这份涂装，可将其所在列设为起点，也可设为导航目标。";
    button.append(node("strong", entry.name), node("small", entry.author || "作者未填写"));
    if (detailed) {
      const model = [entry.car_name, `车辆 ID ${entry.car_id}`].filter(Boolean).join(" · ");
      button.append(node("small", model), node("small", position(entry)),
        node("small", entry.game_date?.replaceAll("-", "/") || "日期未知"));
    } else {
      button.append(node("small", `${entry.car_name || entry.car_id} · ${position(entry)}`));
    }
    button.addEventListener("click", () => selectResult(key));
    row.append(imageFor(entry, "thumb"), button);
    fragment.append(row);
  }
  if (!resultKeys.length) fragment.append(node("p", "没有符合条件的涂装。", "empty"));
  list.replaceChildren(fragment);
}

function drawDetails() {
  const summary = [byId("count").textContent];
  for (const suffix of ["", "2"]) {
    const query = byId("query" + suffix).value.trim();
    if (query) summary.push(byId("field" + suffix).value + "「" + query + "」");
  }
  byId("result-summary").textContent = summary.join(" · ");
  displayResults(byId("result-details"), true);
}

byId("expand-results").addEventListener("click", () => {
  hideHover();
  drawDetails();
  resultsDialog.showModal();
});
resultsDialog.addEventListener("close", () => {
  if (!resultsDialog.open) {
    hideHover();
    byId("result-details").replaceChildren();
  }
});

function drawResults(keys) {
  hideHover();
  resultKeys = keys;
  if (selected && !keys.includes(selected)) {
    selected = undefined;
    drawNeighbours();
    updateControls();
  }
  displayResults(byId("results"), false);
  byId("count").textContent = `${keys.length} 个结果`;
  byId("expand-results").disabled = false;
  if (resultsDialog.open) drawDetails();
}

async function search() {
  if (!view) return;
  const id = ++searchVersion;
  byId("expand-results").disabled = true;
  const query = byId("query").value;
  const query2 = byId("query2").value;
  try {
    const {keys} = query.trim() || query2.trim() ? await request("search", {
      query, query2, field: byId("field").value, field2: byId("field2").value,
    }) : {keys: [...entries.keys()]};
    if (id === searchVersion) drawResults(keys);
  } catch (error) {
    if (id === searchVersion) notice(error.message);
  }
}

async function load(action, options, automatic = false) {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    const next = await request(action, options);
    const changed = view && next.revision !== view.revision;
    const positionsChanged = view && next.order_revision !== view.order_revision;
    if (positionsChanged || changed && capture || view?.save !== next.save) {
      clearNavigation();
    }
    view = next;
    stale = false;
    entries = new Map(view.entries.map(entry => [entry.key, entry]));
    positions = new Map(view.entries.map(entry => [entry.column * 2 + entry.row, entry]));
    if (!entries.has(selected)) selected = undefined;
    byId("source").textContent = view.copy ? "存档副本" : "游戏存档";
    byId("save-path").textContent = view.save;
    applyStatus(view.status);
    drawCalibration();
    drawNeighbours();
    await search();
    const guidance = positionsChanged ? `已更新位置 · ${view.entries.length} 份涂装 / ${view.columns} 列。请重新选择起点后定位。`
      : "涂装资料已更新，列表顺序未变。";
    notice([changed ? (automatic ? "检测到存档改动。" : "") + guidance : "", view.warning].filter(Boolean).join(" "));
  } catch (error) {
    stale = true;
    notice(error.message);
    if (!view) {
      byId("source").textContent = byId("status-title").textContent = "尚未读取存档";
      byId("sources").open = true;
      byId("dialog-reason").textContent = "载入存档后可查看当前写入条件。";
      byId("neighbours").replaceChildren(node("p", "请先选择游戏存档或存档副本。", "empty"));
    }
  } finally {
    busy = false;
    updateControls();
  }
}

async function check() {
  if (!view || busy || checkPending || document.hidden) return;
  checkPending = true;
  const checked = view;
  const checkedSession = session;
  try {
    const [result, navigation] = await Promise.all([
      request("check"),
      checkedSession ? request("status").catch(() => null) : null,
    ]);
    if (checked !== view || busy) return;
    applyStatus(result.status);
    if (navigation && checkedSession === session) {
      if (!navigation.active) {
        clearNavigation("定位已结束，可重新选择起点和目标。");
        drawNeighbours();
      } else {
        if (waitingEnd !== navigation.waiting_end || routeProblem !== navigation.invalid) {
          byId("route").textContent = navigation.message;
        }
        waitingEnd = navigation.waiting_end;
        routeProblem = navigation.invalid;
        showSession(navigation.message);
      }
      updateControls();
    }
    if (result.changed || stale) await load("refresh", {}, true);
  } catch (error) {
    if (checked === view && !busy) {
      stale = true;
      notice(error.message + " 可使用「刷新位置」重试。");
      updateControls();
    }
  } finally {
    checkPending = false;
  }
}

async function choose(copy) {
  if (busy) return;
  busy = true;
  updateControls();
  let result;
  try {
    result = await request("pick", {kind: "directory", initial: view?.save || ""}, "api/navigator/pick");
  } catch (error) {
    notice(error.message);
  } finally {
    busy = false;
    updateControls();
  }
  if (result?.path) await load("load", {save: result.path, copy});
}

async function command(action, values, after) {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    const result = await request(action, values);
    if (result.session) session = result.session;
    if ("waiting_end" in result) {
      waitingEnd = result.waiting_end;
      routeProblem = "";
    }
    if (result.calibration) {
      view.calibration = result.calibration;
      drawCalibration();
    }
    if (result.message) byId("route").textContent = result.message;
    after?.(result);
    if (session && result.message) showSession(result.message);
  } catch (error) {
    byId("route").textContent = error.message;
  } finally {
    busy = false;
    updateControls();
  }
}

function startFrom(key) {
  const chooseOrigin = () => {
    const column = key === "first" ? 1 : entries.get(key).column;
    clearNavigation("选中要找的涂装，点击「设为导航目标」。");
    origin = key;
    readout(`起点 · 第 ${column} 列`, byId("route").textContent);
    drawNeighbours();
    updateControls();
  };
  if (session) return command("stop", {}, chooseOrigin);
  chooseOrigin();
}

function showSession(message) {
  const entry = entries.get(target);
  readout(message, entry ? `${entry.name} · ${position(entry)}` : "滚动完成后切回工具，选择实际落点并记录。");
}

byId("auto").addEventListener("click", () => load("load"));
byId("game").addEventListener("click", () => choose(false));
byId("copy").addEventListener("click", () => choose(true));
byId("refresh").addEventListener("click", () => load(view ? "refresh" : "load"));
byId("search").addEventListener("input", search);
byId("search").addEventListener("submit", event => { event.preventDefault(); search(); });
byId("clear").addEventListener("click", () => {
  byId("query").value = byId("query2").value = "";
  search();
});
byId("first").addEventListener("click", () => startFrom("first"));
byId("selected").addEventListener("click", () => startFrom(selected));
byId("target").addEventListener("click", () => {
  const key = selected;
  command("start", {from_first: origin === "first", start: origin, target: key}, () => {
    target = key;
    drawNeighbours();
  });
});
byId("confirm").addEventListener("click", () => command("confirm"));
byId("reset").addEventListener("click", () => {
  if (session) return command("reset");
  clearNavigation("已清除起点。");
  updateControls();
});
byId("stop").addEventListener("click", () => {
  command("stop", {}, () => {
    clearNavigation("定位已结束，可重新选择起点和目标。");
    drawNeighbours();
  });
});
for (const id of ["direction", "wheel"]) {
  byId(id).addEventListener("click", () => command(id, {start: selected}, () => {
    capture = true;
    origin = target = undefined;
    drawNeighbours();
    byId("route").textContent += "。滚动完成后切回工具，选择实际落点并记录。";
  }));
}
byId("record").addEventListener("click", () => command("record", {end: selected}, () => {
  clearNavigation("已保存测量记录。");
}));
byId("abandon").addEventListener("click", () => command("stop", {}, () => {
  clearNavigation("已放弃本次样本。");
}));
byId("reset-calibration").addEventListener("click", () => {
  if (window.confirm("清除已有的滚轮校准记录？")) command("reset_calibration", {}, () => {
    clearNavigation("已重置校准。");
    drawNeighbours();
  });
});
document.addEventListener("keydown", event => {
  const id = {F1: "confirm", F2: "reset", F3: "stop"}[event.key];
  if (!id || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      event.target.closest?.("input, select, textarea, [contenteditable], dialog, [popover]")) return;
  const control = byId(id);
  if (control.disabled) return;
  event.preventDefault();
  if (!event.repeat) control.click();
});
document.addEventListener("visibilitychange", check);
setInterval(check, 2500);


const menu = byId("field-menu");
let fieldButton;
function setField(button, field) {
  button.value = field;
  button.replaceChildren(document.createTextNode(field), icon("arrow_drop_down"));
  button.setAttribute("aria-label", (button.id === "field" ? "第一" : "第二") + "条件字段，" + field);
}
function openFields(button) {
  menu.hidePopover();
  if (fieldButton) fieldButton.setAttribute("aria-expanded", "false");
  fieldButton = button;
  menu.replaceChildren(...fields.map(field => {
    const option = node("button", field);
    option.setAttribute("role", "menuitemradio");
    option.setAttribute("aria-checked", String(field === button.value));
    if (field === button.value) option.append(icon("check"));
    option.onclick = () => {
      setField(button, field);
      menu.hidePopover();
      button.focus();
      search();
    };
    return option;
  }));
  menu.showPopover();
  button.setAttribute("aria-expanded", "true");
  const rect = button.getBoundingClientRect();
  menu.style.left = Math.max(8, Math.min(rect.left, innerWidth - menu.offsetWidth - 8)) + "px";
  menu.style.top = (rect.bottom + menu.offsetHeight + 12 <= innerHeight ?
    rect.bottom + 4 : Math.max(8, rect.top - menu.offsetHeight - 4)) + "px";
  menu.querySelector('[aria-checked="true"]').focus({preventScroll: true});
}
for (const [id, field] of [["field", "作者"], ["field2", "涂装名"]]) {
  const button = byId(id);
  setField(button, field);
  button.onclick = () => openFields(button);
  button.onkeydown = event => {
    if (event.key === "ArrowDown") { event.preventDefault(); openFields(button); }
  };
}
menu.addEventListener("beforetoggle", event => {
  if (event.newState === "closed") fieldButton?.setAttribute("aria-expanded", "false");
});
menu.onkeydown = event => {
  const items = [...menu.children];
  const index = items.indexOf(document.activeElement);
  const next = {ArrowDown: (index + 1) % items.length, ArrowUp: (index + items.length - 1) % items.length,
    Home: 0, End: items.length - 1};
  if (event.key in next) {
    event.preventDefault();
    items[next[event.key]].focus();
  } else if (event.key === "Escape" || event.key === "Tab") {
    menu.hidePopover();
    fieldButton.focus();
  }
};

const tabs = document.querySelectorAll("[data-tab]");
function showTab(id) {
  for (const tab of tabs) {
    const active = tab.dataset.tab === id;
    tab.setAttribute("aria-pressed", String(active));
    byId(tab.dataset.tab).hidden = !active;
  }
}
const tabHelp = {
  navigation: "设置起点、选择目标，或重置导航。",
  calibration: "确定滚轮方向并测量每格移动的列数。",
  records: "查看每次测量的起止列与滚轮格数。",
};
for (const tab of tabs) {
  tab.dataset.help = tabHelp[tab.dataset.tab];
  tab.onclick = () => showTab(tab.dataset.tab);
}
byId("conditions").onclick = () => byId("status-dialog").showModal();
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", event => {
    const rect = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
  });
}
for (const [id, description] of Object.entries({
  clear: "清空两个条件，显示全部涂装。", field: "选择第一个搜索字段。", field2: "选择第二个搜索字段。",
  auto: "自动发现当前游戏存档。", game: "选择要读取的游戏存档目录。", copy: "选择本地存档副本。",
  refresh: "重新读取存档，按当前涂装顺序计算行列。", conditions: "查看当前存档写入条件。",
})) byId(id).dataset.help = description;
for (const eventName of ["pointerover", "focusin"]) {
  document.addEventListener(eventName, event => {
    const control = event.target.closest("[data-help]");
    if (control) byId("help").textContent = control.dataset.help;
  });
}
for (const eventName of ["scroll", "blur", "resize"]) window.addEventListener(eventName, hideHover, true);
window.addEventListener("resize", () => {
  menu.hidePopover();
  revealActiveTile();
});
document.addEventListener("keydown", event => { if (event.key === "Escape") hideHover(); });

if (location.hash === "#calibration") showTab("calibration");
load("load").then(() => {
  if (location.hash === "#calibration") byId("calibration").scrollIntoView({block: "nearest"});
});
