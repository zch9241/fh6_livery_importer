"use strict";

const byId = id => document.getElementById(id);
const fields = ["全部字段", "车辆 ID", "车型", "涂装名", "作者"];
let view, entries, positions, selected, origin, target, session;
let capture = false;
let waitingEnd = false;
let routeProblem = "";
let busy = false;
let loadingSave = false;
let stale = false;
let searchVersion = 0;
let searchPending = false;
let searchError = null;
let lastSearch = null;
let resultKeys = [];
let selectionTimer;
let checkPending = false;
let inspected, authorSession;
let editing = false;

function node(tag, content, classes) {
  const element = document.createElement(tag);
  if (content !== undefined) element.textContent = content;
  if (classes) element.className = classes;
  return element;
}

function icon(name) {
  const glyph = node("span", name, "ui-icon");
  glyph.setAttribute("aria-hidden", "true");
  return glyph;
}

async function request(action, values = {}, route = "api/navigator") {
  const response = await MaterialUI.request(route, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    signal: action === "search" ? AbortSignal.timeout(10000) : undefined,
    body: JSON.stringify({action, page: view?.page, revision: view?.revision, session, ...values}),
  });
  return MaterialUI.readJSON(response);
}

function notice(message = "", tone, ...details) {
  const element = byId("notice");
  if (tone) element.dataset.tone = tone;
  else delete element.dataset.tone;
  element.replaceChildren();
  if (message) element.append(node("strong", message));
  element.append(...details);
}

function applyStatus(status) {
  if (view) view.status = status;
  updateAuthorActions();
  byId("status").dataset.tone = status.writable ? "success" : "warning";
  byId("status-icon").textContent = status.writable ? "check_circle" : "lock";
  byId("status-title").textContent = status.writable ? "存档可写" : "存档只读";
  byId("reason").textContent = status.writable ? status.reason : MaterialUI.errorSummary(status.reason);
  const details = byId("dialog-reason");
  if (details.dataset.reason === status.reason) return;
  details.dataset.reason = status.reason;
  if (status.writable) details.textContent = status.reason;
  else details.replaceChildren(MaterialUI.errorNotice("存档只读", status.reason));
}

function resultsLocked() {
  return busy || stale || searchPending || Boolean(searchError);
}

function updateControls() {
  updateAuthorActions();
  byId("first").setAttribute("aria-pressed", String(origin === "first"));
  byId("selected").setAttribute("aria-pressed", String(Boolean(origin && origin !== "first")));
  const unavailable = busy || stale || !view?.columns;
  const locked = resultsLocked();
  const selectionUnavailable = locked || !view?.columns || !selected;
  const calibration = view?.calibration;
  byId("suggest-fps").disabled = busy || Boolean(session) || !calibration?.ready;
  byId("effective-fps").disabled = busy || Boolean(session);
  byId("first").disabled = unavailable || locked || capture;
  byId("selected").disabled = selectionUnavailable || capture;
  byId("target").disabled = selectionUnavailable || capture || !origin;
  const navigating = Boolean(session) && !capture;
  byId("confirm").disabled = unavailable || !navigating || !waitingEnd || Boolean(routeProblem);
  byId("reset").disabled = busy || capture || (!origin && !navigating) || (navigating && (unavailable || Boolean(routeProblem)));
  byId("reset").dataset.tooltip = navigating ? "从起点重新计数并保留目标。" : "清除已选起点，重新设置导航。";
  byId("stop").disabled = busy || !navigating;
  byId("direction").disabled = selectionUnavailable || capture || Boolean(calibration?.direction || calibration?.error);
  byId("wheel").disabled = selectionUnavailable || capture || !calibration?.direction || calibration.ready;
  const trial = capture === "trial";
  const startColumn = entries?.get(selected)?.column;
  const trialHint = trial ? "" : session ? "请先结束当前会话。" :
    !calibration?.ready ? "请先在「校准」中完成定向和两次测量。" :
    !startColumn || startColumn === 1 || startColumn === view.columns ? "请在首列和末列之间选择起点。" : "";
  byId("trial-hint").textContent = trialHint;
  byId("trial").disabled = selectionUnavailable || Boolean(session || trialHint);
  byId("overlay-title").parentElement.hidden = !session && !byId("records").hidden && byId("experiment").open;
  byId("trial-save").disabled = selectionUnavailable || !trial;
  byId("trial-cancel").disabled = busy || !trial;
  for (const id of ["trial-condition", "trial-mode", "trial-fps", "trial-frames"]) byId(id).disabled = busy || trial;
  byId("record").disabled = selectionUnavailable || !capture || trial;
  byId("abandon").disabled = busy || !capture || trial;
  byId("reset-calibration").disabled = busy || !view || trial;
  for (const id of ["auto", "game", "copy", "refresh"]) byId(id).disabled = busy;
  byId("expand-results").disabled = !view || locked;
  for (const id of ["results", "result-details"]) {
    const list = byId(id);
    const disabled = String(locked);
    if (list.dataset.selectionDisabled === disabled) continue;
    list.dataset.selectionDisabled = disabled;
    for (const control of list.querySelectorAll(".select-entry")) control.disabled = locked;
  }
}

function drawCalibration() {
  const {ready, direction, measurements, retry, samples, error} = view.calibration;
  byId("fps-suggestions").replaceChildren();
  const status = byId("calibration-status");
  if (error) {
    status.replaceChildren(node("strong", "校准记录无法读取"), node("p", "重置校准后可重新测量。"),
      MaterialUI.errorDetails("读取失败详情", error));
  } else if (!direction) {
    status.replaceChildren(node("strong", "等待定向"),
      node("p", "选择游戏当前列的涂装，开始定向后切回游戏向下滚动。"));
  } else if (retry) {
    status.replaceChildren(node("strong", "两次测量结果不同"), node("p", "请重新测量两次。"));
  } else if (ready) {
    status.replaceChildren(node("strong", "校准完成"), node("span", `${samples.at(-1).ratio} 列/格`));
  } else {
    status.replaceChildren(node("strong", "方向已确认"), node("span", `已测量 ${measurements}/2 次`),
      node("p", "选择游戏当前列，然后开始滚轮测量。"));
  }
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
  return `第 ${entry.column} 列${entry.row === 1 ? "上排" : "下排"}`;
}

function readout(title, ...details) {
  if (byId("overlay-title").textContent !== title) byId("overlay-title").textContent = title;
  const existing = byId("overlay-text");
  if (existing.childElementCount !== details.length
      || !details.every((detail, index) => detail === existing.children[index].textContent)) {
    existing.replaceChildren(...details.map(detail => node("span", detail)));
  }
}

function clearNavigation(message = "") {
  origin = target = session = undefined;
  capture = waitingEnd = false;
  routeProblem = "";
  byId("route").textContent = message;
  readout("等待选择起点", "从首列开始，或在列表中选中当前列的一份涂装。");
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
  button.append(image);
  image.addEventListener("error", () => button.replaceWith(placeholder), {once: true});
  image.src = path;
  const caption = () => {
    const facts = node("div", undefined, "caption-facts");
    for (const value of [entry.author, entry.game_date?.replaceAll("-", "/"), position(entry)]) {
      if (value) facts.append(node("span", value));
    }
    return facts;
  };
  button.addEventListener("pointerenter", event => {
    if (event.pointerType !== "mouse") return;
    hideHover();
    selectionTimer = setTimeout(() => {
      if (!button.isConnected || !button.matches(":hover") || byId("image-dialog").open) return;
      const hover = byId("hover-image");
      const preview = image.cloneNode();
      preview.loading = "eager";
      const description = node("div", undefined, "image-caption");
      description.append(node("strong", entry.name), caption());
      hover.replaceChildren(preview, description);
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
    byId("image-caption").replaceChildren(caption());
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
  const current = entries?.get(selected) || entries?.get(target);
  byId("selection").textContent = current ? (selected ? "已选  " : "目标  ") + current.name : "请从搜索结果中选择涂装";
  byId("place").hidden = !current;
  byId("place").textContent = current ? position(current) : "";
  if (inspected?.entry !== current) inspectSelection(current);
  gallery.replaceChildren();
  if (!byId("neighbour-panel").open) return;
  const entry = current || view?.entries[0];
  if (!entry) {
    gallery.append(node("p", "存档没有涂装", "ui-empty"));
    return;
  }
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
      card.title = `${item.name}\n${position(item)}`;
      stack.append(card);
    }
    gallery.append(stack);
  }
  revealActiveTile();
}

byId("neighbour-panel").addEventListener("toggle", () => {
  if (view) drawNeighbours();
});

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
  if (resultsLocked()) return;
  const list = byId("results");
  const button = list.querySelector(`[data-key="${CSS.escape(key)}"]`);
  if (!button) return;
  list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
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

function cardSummary(entry, detailed) {
  const summary = MaterialUI.liverySummary(entry, {
    name: entry.name, model: entry.car_name || `车辆 ID ${entry.car_id}`, author: entry.author || "作者未填写",
  });
  if (detailed && entry.car_name) summary.append(node("span", `车辆 ID ${entry.car_id}`, "hint"));
  summary.append(node("strong", position(entry), "result-position"));
  return summary;
}

function displayResults(list, detailed) {
  const fragment = document.createDocumentFragment();
  const locked = resultsLocked();
  for (const key of resultKeys) {
    const entry = entries.get(key);
    const row = node("div", undefined, "result livery-card");
    const button = node("button", undefined, "select-entry");
    button.dataset.key = key;
    button.disabled = locked;
    button.setAttribute("aria-pressed", String(key === selected));
    button.append(cardSummary(entry, detailed));
    button.addEventListener("click", () => selectResult(key));
    row.append(imageFor(entry, "thumb"), button, MaterialUI.previewButton({
      save: view.save, copy: view.copy, revision: view.revision, key: entry.key,
    }, entry.name || entry.key));
    fragment.append(row);
  }
  if (!resultKeys.length) fragment.append(node("p", view.entries.length ? "无匹配涂装" : "存档没有涂装", "ui-empty"));
  list.replaceChildren(fragment);
}

function redrawCard(entry) {
  for (const id of ["results", "result-details"]) {
    const button = byId(id).querySelector(`[data-key="${CSS.escape(entry.key)}"]`);
    if (button) button.replaceChildren(cardSummary(entry, id === "result-details"));
  }
}

function duplicateText(entry) {
  if (entry.pending || !view.analysisDone) return "尚未完成比对";
  if (entry.other_identical_bodies == null) return "无法核对";
  if (entry.other_identical_bodies) return `另有 ${entry.other_identical_bodies} 份相同正文`;
  return view.incomplete ? "可读取的涂装中未发现重复" : "未发现相同正文";
}

async function analyzeCards(snapshot) {
  const status = byId("analysis-status");
  const pending = snapshot.entries.filter(entry => entry.pending);
  try {
    for (let i = 0; i < pending.length; i += 16) {
      if (snapshot !== view || stale) return;
      if (editing) {
        snapshot.paused = true;
        status.textContent = "修改作者期间暂停分析。";
        return;
      }
      const batch = pending.slice(i, i + 16);
      status.textContent = `正在分析纹饰和重复涂装… 已处理 ${snapshot.entries.length - pending.length + i} 份，共 ${snapshot.entries.length} 份`;
      snapshot.reading = request("inspect", {keys: batch.map(entry => entry.key)});
      const {results} = await snapshot.reading;
      if (snapshot !== view || stale) return;
      for (const entry of batch) {
        Object.assign(entry, results[entry.key], {pending: false});
        redrawCard(entry);
      }
    }
    const counts = new Map();
    for (const {body_sha256: hash} of snapshot.entries) {
      if (hash) counts.set(hash, (counts.get(hash) || 0) + 1);
      else snapshot.incomplete = true;
    }
    for (const entry of snapshot.entries) {
      if (!entry.body_sha256) continue;
      entry.other_identical_bodies = counts.get(entry.body_sha256) - 1;
      if (entry.other_identical_bodies) redrawCard(entry);
    }
    snapshot.analysisDone = true;
    if (inspected?.duplicate) inspected.duplicate.textContent = duplicateText(inspected.entry);
    status.textContent = snapshot.entries.length ? "生成检测为实验性功能。重复标记仅比较本存档中可读取的涂装正文。" : "";
  } catch (error) {
    if (snapshot !== view || stale) return;
    const retry = node("button", "重试分析", "border ui-action compact");
    retry.onclick = () => analyzeCards(snapshot);
    status.replaceChildren(MaterialUI.errorNotice("涂装分析中断", error), retry);
  }
}

function facts(rows) {
  const list = node("dl", undefined, "selection-facts");
  for (const [label, value] of rows) {
    if (value != null) list.append(node("dt", label), node("dd", value));
  }
  return list;
}

async function inspectSelection(entry) {
  const panel = byId("selection-data");
  const current = inspected = entry ? {entry} : null;
  byId("inspector").hidden = !entry;
  byId("edit-actions").hidden = true;
  panel.replaceChildren();
  if (!entry) return;
  panel.append(node("p", "正在读取元数据…", "hint"));
  try {
    const {results} = await request("inspect", {keys: [entry.key], detail: true});
    if (current !== inspected) return;
    const detail = current.detail = results[entry.key];
    const overview = facts([["车型", entry.car_name || `车辆 ID ${entry.car_id}`],
      ["作者", detail.author === "" ? "作者未填写" : detail.author ?? "无法读取"],
      ["生成检测（实验性）", MaterialUI.generationLabels[detail.generation?.status] ?? "尚未分析"],
      ["相同正文", duplicateText(entry)]]);
    current.duplicate = overview.lastElementChild;
    const extra = node("details", undefined, "sources");
    extra.append(node("summary", "涂装元数据与检测依据"), facts([
      ["目录", entry.key], ["车辆 ID", entry.car_id], ["header 身份字段", detail.identity ?? "无法读取"],
      ["C_livery 身份字段", detail.body_identity ?? "无法读取"], ...MaterialUI.metadataRows(detail),
    ]), MaterialUI.metadataExtras(detail));
    panel.replaceChildren(overview, extra);
    const issues = [...Object.values(detail.errors), ...MaterialUI.metadataIssues(detail)];
    if (issues.length) panel.append(MaterialUI.errorDetails("需要核对", issues.join("\n")));
    byId("edit-actions").hidden = !view.author_tools;
    updateAuthorActions();
  } catch (error) {
    if (current !== inspected) return;
    const retry = node("button", "重试", "border ui-action compact");
    retry.onclick = () => inspectSelection(entry);
    panel.replaceChildren(MaterialUI.errorNotice("元数据读取失败", error), retry);
  }
}

const editDialog = byId("edit-dialog");
const editStatus = byId("edit-status");
const jobStorage = "fh6-active-job";

function updateAuthorActions() {
  const detail = inspected?.detail;
  const reason = !detail?.id ? "仅支持修改可核对的普通涂装目录。"
    : !view.status.writable ? "请关闭游戏并等待同步结束后再修改作者。"
    : session ? "请先结束定位、测量或实验。" : "";
  const blocked = Boolean(reason || resultsLocked() || !selected || editing);
  byId("edit-author").disabled = blocked;
  byId("undo-author").hidden = !detail?.undoable;
  byId("undo-author").disabled = blocked;
  byId("edit-hint").textContent = reason;
}

function editStep(title, message) {
  const body = node("div", message);
  byId("edit-body").replaceChildren(body);
  byId("edit-title").textContent = title;
  byId("edit-title").focus();
  return body;
}

async function authorAPI(route, data) {
  const response = await MaterialUI.request("api/" + route, {
    cache: "no-store", signal: AbortSignal.timeout(30000),
    ...(data && {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)}),
  });
  return MaterialUI.readJSON(response);
}

async function authorJob(inputs, status) {
  const {id, action, save, save_copy, session} = inputs;
  // The home page can resume polling this job after a reload or a lost response.
  if (sessionStorage.getItem(jobStorage)) throw new Error("请返回首页核对上次任务进度。");
  sessionStorage.setItem(jobStorage, JSON.stringify({id, action, save, save_copy, session, mode: "author"}));
  let job;
  try {
    job = await authorAPI("author/start", inputs);
  } catch (error) {
    if (error.kind === "server" && [400, 403, 409].includes(error.status)) {
      sessionStorage.removeItem(jobStorage);
      throw error;
    }
    job = await authorAPI("job/" + id);
  }
  while (job.id === id && job.mode === "author" && job.status === "running") {
    status.textContent = job.phase === "backup" ? "正在创建全量备份…" :
      job.phase === "write" ? "正在写入并回读涂装…" : "正在校验存档…";
    if (job.progress?.count != null) status.append(node("span", ` 已处理 ${job.progress.count} 个文件`));
    await new Promise(resolve => setTimeout(resolve, 350));
    job = await authorAPI("job/" + id);
  }
  if (job.id !== id || job.mode !== "author" || !(job.status === "error" || job.status === "done" && job.result)) {
    throw new Error("无法核对作者任务状态。");
  }
  sessionStorage.removeItem(jobStorage);
  if (job.status === "error") throw new Error(job.error);
  return job.result;
}

async function editAuthor(undo) {
  if (byId(undo ? "undo-author" : "edit-author").disabled) return;
  const {detail, entry} = inspected;
  const save = {save: view.save, save_copy: view.copy};
  const active = body => editDialog.open && body.isConnected;
  const cancel = editDialog.querySelector("button");
  function lock(value) {
    cancel.disabled = value;
    editDialog.setAttribute("aria-busy", String(value));
  }
  function failure(body, title, error) {
    if (!active(body)) return;
    authorSession = null;
    body.replaceChildren(MaterialUI.errorNotice(title, error, "请返回首页核对任务进度，再刷新位置。"));
  }
  async function commit(inputs) {
    lock(true);
    const body = editStep(undo ? "撤销作者修改" : "修改作者", "正在提交作者任务…");
    try {
      await view.reading?.catch(() => {});
      await authorJob(inputs, body);
      editStatus.textContent = undo ? "已撤销上次作者修改。" : "作者已修改。";
      editDialog.close();
      await load("refresh", {}, true);
      editStatus.focus();
    } catch (error) {
      failure(body, "无法确认作者修改结果", error);
    } finally {
      lock(false);
    }
  }
  async function preview(author) {
    const body = editStep(undo ? "撤销作者修改预览" : "作者修改预览", "正在校验涂装和作者字段…");
    const inputs = {...save, target: detail.id, action: undo ? "undo" : "change", author, session: authorSession?.id};
    try {
      const plan = await authorAPI("author/preview", inputs);
      if (!active(body)) return;
      MaterialUI.showAuthorPreview(body, plan, undo, entry.car_name || `车辆 ID ${entry.car_id}`,
        imageFor(entry, "thumb"), () => commit({...inputs, id: plan.id, token: plan.token}));
    } catch (error) {
      failure(body, "作者修改预览失败", error);
    }
  }
  async function choose() {
    const body = editStep("修改作者", "正在读取存档作者…");
    try {
      if (!authorSession) {
        lock(true);
        authorSession = await authorJob({...save, action: "open", id: "author-" + crypto.randomUUID().replaceAll("-", "")}, body);
        if (authorSession.recovery) {
          editStatus.textContent = "已处理上次中断的作者操作，请重新核对涂装。";
          lock(false);
          editDialog.close();
          await load("refresh", {}, true);
          return;
        }
        lock(false);
      }
      const result = await authorAPI("author/authors", save);
      if (active(body)) MaterialUI.showAuthorChoices(body, detail, result, preview);
    } catch (error) {
      failure(body, "无法准备作者修改", error);
    } finally {
      if (active(body)) lock(false);
    }
  }
  editing = true;
  editStatus.replaceChildren();
  editDialog.showModal();
  if (undo) return preview();
  if (authorSession) return choose();
  const body = editStep("修改作者", "首次修改前会创建并校验全量备份。请保持游戏关闭并等待同步结束。");
  const actions = node("div", undefined, "ui-action-row ui-dialog-actions");
  const start = node("button", "备份并继续", "primary ui-action");
  start.onclick = choose;
  actions.append(start);
  body.append(facts([["目标涂装", entry.name], [view.copy ? "存档副本" : "游戏存档", view.save]]), actions);
}

byId("edit-author").onclick = () => editAuthor(false);
byId("undo-author").onclick = () => editAuthor(true);
editDialog.oncancel = event => { if (editDialog.getAttribute("aria-busy") === "true") event.preventDefault(); };
editDialog.onclose = () => {
  editing = false;
  if (view.paused && !loadingSave) {
    view.paused = false;
    analyzeCards(view);
  }
  byId("edit-body").replaceChildren();
  updateAuthorActions();
};

function drawDetails() {
  const summary = byId("result-summary");
  const conditions = node("dl");
  const {field, field2, query, query2} = lastSearch || {};
  for (const [name, queryText] of [[field, query], [field2, query2]]) {
    const query = queryText?.trim();
    if (query) {
      const pair = node("div");
      pair.append(node("dt", name), node("dd", query));
      conditions.append(pair);
    }
  }
  summary.replaceChildren(node("strong", byId("count").textContent));
  if (conditions.childElementCount) summary.append(conditions);
  displayResults(byId("result-details"), true);
}

byId("expand-results").addEventListener("click", () => {
  if (resultsLocked()) return;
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
  displayResults(byId("results"), false);
  byId("count").textContent = `${keys.length} 个结果`;
  if (resultsDialog.open) drawDetails();
}

function showSearchStatus() {
  for (const id of ["search-status", "dialog-search-status"]) {
    const status = byId(id);
    status.hidden = !searchPending && !searchError && !stale;
    status.dataset.tone = searchError || stale ? "warning" : "";
    status.replaceChildren();
    if (searchPending) {
      status.textContent = loadingSave ? "正在读取存档…" : "正在搜索…";
    } else if (stale) {
      status.textContent = "请刷新位置后再选择涂装。";
    } else if (searchError) {
      status.append(MaterialUI.errorNotice("搜索失败", searchError,
        lastSearch ? "当前显示上一次成功的结果。" : "请重试搜索。"));
      const retry = node("button", "重试搜索", "border ui-action compact");
      retry.type = "button";
      retry.addEventListener("click", search);
      status.append(retry);
    }
  }
  updateControls();
}

async function search() {
  if (!view || loadingSave || stale) return;
  const id = ++searchVersion;
  const query = Object.fromEntries(["query", "query2", "field", "field2"].map(key => [key, byId(key).value]));
  searchPending = Boolean(query.query.trim() || query.query2.trim());
  searchError = null;
  showSearchStatus();
  try {
    const {keys} = searchPending ? await request("search", query) : {keys: [...entries.keys()]};
    if (id !== searchVersion) return;
    const matching = keys.filter(key => entries.has(key));
    searchPending = false;
    lastSearch = query;
    if (selected && !matching.includes(selected)) {
      selected = undefined;
      drawNeighbours();
    }
    drawResults(matching);
  } catch (error) {
    if (id !== searchVersion) return;
    searchPending = false;
    searchError = error;
  }
  showSearchStatus();
}

async function load(action, options, automatic = false) {
  if (busy) return;
  busy = loadingSave = true;
  searchVersion += 1;
  searchPending = true;
  searchError = null;
  showSearchStatus();
  let loaded = false;
  try {
    const next = await request(action, options);
    const changed = view && next.revision !== view.revision;
    const positionsChanged = view && next.order_revision !== view.order_revision;
    const differentSave = view?.save !== next.save || view?.copy !== next.copy;
    if (positionsChanged || (changed && capture) || differentSave) {
      clearNavigation();
    }
    view = next;
    stale = false;
    if (differentSave) {
      authorSession = null;
      byId("edit-status").replaceChildren();
    }
    for (const entry of view.entries) entry.pending = true;
    entries = new Map(view.entries.map(entry => [entry.key, entry]));
    positions = new Map(view.entries.map(entry => [entry.column * 2 + entry.row, entry]));
    if (differentSave || !entries.has(selected)) selected = undefined;
    if (differentSave || changed) {
      lastSearch = null;
      drawResults([]);
    }
    byId("source").textContent = view.copy ? "存档副本" : "游戏存档";
    byId("save-path").textContent = view.save;
    applyStatus(view.status);
    drawCalibration();
    drawNeighbours();
    analyzeCards(view);
    loaded = true;
    const warnings = view.warning ? [node("p", view.warning)] : [];
    if (positionsChanged) {
      const facts = node("div", undefined, "notice-facts");
      facts.append(node("span", `${view.entries.length} 份涂装`), node("span", `${view.columns} 列`));
      notice("位置已更新", view.warning ? "warning" : "success", facts, node("p", "请重新选择起点。"), ...warnings);
    } else if (changed) {
      notice("涂装资料已更新", view.warning ? "warning" : "success", node("p", "列表顺序未变。"), ...warnings);
    } else if (view.warning) notice(view.warning, "warning");
    else if (action === "refresh" && !automatic) notice("位置已刷新", "success");
    else notice();
  } catch (error) {
    stale = true;
    notice("", "error", MaterialUI.errorNotice(view ? "位置更新失败" : "存档读取失败", error));
    if (!view) {
      byId("source").textContent = byId("status-title").textContent = "尚未读取存档";
      byId("sources").open = true;
      byId("dialog-reason").textContent = "载入存档后可查看当前写入条件。";
      byId("neighbours").replaceChildren(node("p", "请先选择游戏存档或存档副本。", "ui-empty"));
    }
  } finally {
    busy = loadingSave = searchPending = false;
    if (loaded) search();
    else showSearchStatus();
  }
}

async function check() {
  if (!view || busy || editing || checkPending || document.hidden) return;
  checkPending = true;
  const checked = view;
  const checkedSession = session;
  try {
    const [result, navigation] = await Promise.all([
      request("check"),
      checkedSession ? request("status").catch(() => null) : null,
    ]);
    if (checked !== view || busy || editing) return;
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
    if (checked === view && !busy && !editing) {
      stale = true;
      searchVersion += 1;
      searchPending = false;
      notice("", "error", MaterialUI.errorNotice("存档检查失败", error, "使用「刷新位置」重试。"));
      showSearchStatus();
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
    notice("", "error", MaterialUI.errorNotice("选择存档失败", error));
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
    byId("route").replaceChildren(MaterialUI.errorNotice("定位操作未完成", error));
  } finally {
    busy = false;
    updateControls();
  }
}

function startFrom(key) {
  const chooseOrigin = () => {
    const column = key === "first" ? 1 : entries.get(key).column;
    clearNavigation();
    origin = key;
    readout("起点已设置", `第 ${column} 列`, "选中要找的涂装，点击「设为导航目标」。");
    drawNeighbours();
    updateControls();
  };
  if (session) return command("stop", {}, chooseOrigin);
  chooseOrigin();
}

function showSession(message) {
  const entry = entries.get(target);
  if (entry) readout(message, entry.name, position(entry));
  else {
    const [title, ...details] = message.split("\n");
    readout(title, ...details, "滚动完成后切回工具，选择实际落点并记录。");
  }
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
byId("trial-frames").onchange = () => {
  const off = byId("trial-frames").value === "off";
  byId("frame-hint").hidden = off;
  if (off) byId("trial-manual").open = true;
};
for (const id of ["direction", "wheel", "trial"]) {
  byId(id).addEventListener("click", () => {
    const values = {start: selected};
    if (id === "trial") {
      const fps = byId("trial-fps");
      const effective = byId("effective-fps");
      if (!fps.validity.valid || !effective.validity.valid) {
        byId("trial-manual").open = true;
        (fps.validity.valid ? effective : fps).reportValidity();
        return;
      }
      values.trial = {condition: byId("trial-condition").value, mode: byId("trial-mode").value,
        frames: byId("trial-frames").value === "auto",
        fps: fps.value ? fps.valueAsNumber : null,
        effective_fps: effective.value ? effective.valueAsNumber : null};
    }
    command(id, values, () => {
      capture = id;
      origin = target = undefined;
      if (id === "trial") {
        byId("results").querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
        selected = undefined;
      }
      drawNeighbours();
      if (id === "trial") byId("route").textContent = "";
      else byId("route").textContent += "。滚动完成后切回工具，选择实际落点并记录。";
    });
  });
}
byId("trial-save").onclick = () => command("record", {end: selected}, result => {
  clearNavigation(result.message);
  const trial = result.trial_result;
  if (!trial) return;
  const signed = value => value > 0 ? `+${value}` : String(value);
  const rows = [node("strong", `实际落点第 ${trial.actual_column} 列`),
    node("span", `原始估计第 ${trial.estimated_column} 列，误差 ${signed(trial.error)} 列`)];
  if (trial.frame_error) rows.push(node("strong", trial.frame_error));
  if (trial.measured_fps) rows.push(node("span", `滚动期间平均提交 ${trial.measured_fps} FPS，共 ${trial.frame_count} 个帧间隔`));
  const live = trial.live_dynamic;
  if (live?.pause_column != null && live.pause_column !== live.column) {
    rows.push(node("span", `切出游戏时暂估第 ${live.pause_column} 列，尾帧到达后校正到第 ${live.column} 列`));
  }
  if (live && !live.matches_replay) {
    rows.push(node("strong", `实时校正到第 ${live.column} 列，与回放不一致。下方动态补偿使用完整帧数据。`));
  }
  if (trial.input_queue) {
    const queue = trial.input_queue;
    rows.push(node("span", `滚轮排队延迟中位数 ${queue.p50_ms} ms，最长 ${queue.max_ms} ms`));
  }
  for (const [key, label] of [
    ["compensated", `固定补偿（${trial.auto_fixed ? "实测均值 " : ""}${trial.effective_fps} FPS）`],
    ["dynamic", "动态补偿"], ["merged", "逐帧合并"],
  ]) {
    const error = trial[key + "_error"];
    if (error == null) continue;
    const gain = Math.abs(trial.error) - Math.abs(error);
    const row = node("div", undefined, "trial-result");
    row.append(node("strong", label), node("span", `第 ${trial[key + "_column"]} 列，误差 ${signed(error)} 列`));
    if (!trial.boundary) row.append(node("span", gain === 0 ? "绝对误差不变" :
      `绝对误差${gain > 0 ? "减少" : "增加"} ${Math.abs(gain)} 列`));
    rows.push(row);
  }
  byId("route").replaceChildren(...rows, node("span", result.message));
});
byId("trial-cancel").onclick = () => command("stop", {}, () => clearNavigation("已放弃实验，未保存日志。"));
byId("suggest-fps").onclick = () => command("suggest_fps", {}, ({suggestions}) => {
  const list = byId("fps-suggestions");
  list.replaceChildren(node("p", suggestions.length ?
    "按标注帧率或实测均值和滚轮模式分组。选择一组填入补偿帧率中位数。" :
    "未找到可用记录。请自动采集或手动标注帧率，完成单向快速滚动实验，避免触及边界。"));
  const modes = {ratchet: "刻度", free: "自由滚动", unknown: "模式未知", other: "其他模式"};
  for (const item of suggestions) {
    const row = node("div", undefined, "ui-action-row");
    const choose = node("button", `填入 ${item.effective_fps} FPS`, "border ui-action compact");
    choose.onclick = () => {
      byId("effective-fps").value = item.effective_fps;
      byId("effective-fps").focus();
    };
    row.append(choose, node("span", `${item.fps} FPS（${modes[item.mode]}）`),
      node("span", `${item.count} 次实验，估算范围 ${item.low}–${item.high} FPS`));
    list.append(row);
  }
});
byId("record").addEventListener("click", () => command("record", {end: selected}, () => {
  clearNavigation("已保存测量记录。");
}));
byId("abandon").addEventListener("click", () => command("stop", {}, () => {
  clearNavigation("已放弃本次样本。");
}));
const resetCalibrationDialog = byId("reset-calibration-dialog");
byId("reset-calibration").addEventListener("click", () => resetCalibrationDialog.showModal());
byId("confirm-reset-calibration").addEventListener("click", () => {
  resetCalibrationDialog.close();
  command("reset_calibration", {}, () => {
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
byId("experiment").addEventListener("toggle", updateControls);
function showTab(id) {
  for (const tab of tabs) {
    const active = tab.dataset.tab === id;
    tab.setAttribute("aria-pressed", String(active));
    byId(tab.dataset.tab).hidden = !active;
  }
  updateControls();
}
for (const tab of tabs) {
  tab.onclick = () => showTab(tab.dataset.tab);
}
byId("conditions").onclick = () => byId("status-dialog").showModal();
for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", event => {
    if (dialog.getAttribute("aria-busy") === "true") return;
    const rect = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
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
