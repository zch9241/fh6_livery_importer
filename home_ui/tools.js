"use strict";

const authorView = {entered: false, session: null, request: 0, detailRequest: 0, data: null, selected: null, page: 0};
const cacheView = {request: 0, data: null, selected: {backup: new Set(), staging: new Set()}};
const toolDialog = byId("tool-dialog");
const pageSize = 75;
let dialogOrigin;

function toolButton(label, tip, onClick, style) {
  const control = button(label, onClick, `${style || "border"} ui-action compact`);
  return tip ? MaterialUI.withHelp(control, tip) : control;
}

function toolDialogBody(title, closeLabel, origin) {
  const heading = node("h2", title);
  heading.id = "tool-dialog-title";
  heading.tabIndex = -1;
  const header = node("div", undefined, "tool-dialog-head");
  header.append(heading, toolButton(closeLabel, null, () => toolDialog.close()));
  const body = node("div");
  toolDialog.replaceChildren(header, body);
  if (!toolDialog.open) {
    dialogOrigin = origin || document.activeElement;
    toolDialog.showModal();
  }
  heading.focus();
  return body;
}

toolDialog.addEventListener("close", () => {
  if (!state.running && dialogOrigin?.isConnected && !dialogOrigin.disabled) dialogOrigin.focus();
  dialogOrigin = null;
});

function toolBusy(page, busy) {
  state.running = busy;
  updateNavigation();
  if (page === "author") {
    for (const id of ["author-form", "author-list-panel"]) byId(id).inert = busy;
    byId("author-progress").hidden = !busy;
  } else {
    byId("cache-refresh").disabled = busy;
    byId("cache-groups").inert = busy;
  }
}

function authorInputs() {
  return {save: readPath(byId("author-save")), save_copy: byId("author-save-copy").checked};
}

function carLabel(row) {
  return row.car || (row.carid ? `车辆 ID ${row.carid}` : "车型未知");
}

function liveryLabel(name) {
  if (name == null) return "涂装名无法读取";
  return name || "未命名涂装";
}

function authorLabel(name) {
  return name === "" ? "（空）" : (name ?? "无法读取");
}

async function loadSavedLiveries(outcome = "", failed = false) {
  const request = ++authorView.request;
  const selection = authorView.selected?.id;
  const inputs = authorInputs();
  const panel = byId("author-list-panel");
  const submit = byId("author-form").querySelector("button[type='submit']");
  submit.disabled = true;
  panel.inert = true;
  selectLivery(null);
  fieldError("author-save", "");
  message("author-status", "正在读取存档涂装…");
  try {
    const result = await api("author/list", inputs);
    if (request !== authorView.request) return;
    if (authorView.session?.version !== result.version) {
      authorView.session = null;
      throw new Error("当前存档版本已变化，请重新读取并备份存档。");
    }
    authorView.data = result;
    panel.hidden = false;
    const location = byId("author-location");
    const backup = node("details");
    backup.open = Boolean(location.querySelector("details[open]"));
    backup.append(node("summary", "本次全量备份清单"), node("p", authorView.session.backup_manifest));
    location.replaceChildren(details([["实际存档路径", result.save_root], ["账号目录", inputs.save_copy ? null : result.account]]), backup);
    message("author-car-error", result.car_error, true);
    let currentMessage = result.error || outcome;
    if (result.recovery) {
      currentMessage = result.recovery.phase === "done"
        ? "已完成上次中断的作者操作。" : "上次作者操作已中止，原涂装已保留。";
    }
    message("author-status", currentMessage, Boolean(result.error) || (failed && !result.recovery));
    renderLiveries(selection);
    scanGeneration(result.rows, inputs, request);
  } catch (error) {
    if (request !== authorView.request) return;
    authorView.data = null;
    panel.hidden = true;
    if (outcome) {
      message("author-status", outcome, failed);
      const status = byId("author-status");
      if (!failed) status.dataset.tone = "warning";
      status.append(MaterialUI.errorNotice("无法刷新存档涂装", error));
    } else if (error.field === "save") {
      fieldError("author-save", error);
      message("author-status", "");
      byId("author-save").focus();
    } else {
      message("author-status", error, true);
    }
  } finally {
    if (request === authorView.request) {
      submit.disabled = false;
      panel.inert = state.running;
    }
  }
}

async function scanGeneration(rows, inputs, request) {
  const status = byId("author-detection");
  const filter = byId("author-generation");
  const pending = rows.filter(row => !row.generation && row.body_sha256);
  status.replaceChildren();
  // Keep the selection and keyboard focus stable while badges fill in.
  filter.disabled = pending.length > 0;
  try {
    for (let i = 0; i < pending.length; i += 24) {
      status.textContent = `正在分析纹饰… 已处理 ${i} 份，共 ${pending.length} 份`;
      const batch = pending.slice(i, i + 24);
      const targets = batch.map(({id, body_sha256}) => ({id, body_sha256}));
      const {results} = await api("author/generation", {...inputs, targets});
      if (request !== authorView.request) return;
      for (const row of batch) {
        row.generation = results[row.id];
        const badge = authorView.badges.get(row);
        if (badge) badge.replaceWith(MaterialUI.generationBadge(row.generation));
      }
    }
    filter.disabled = false;
    if (pending.length && filter.value) renderLiveries();
    status.replaceChildren();
  } catch (error) {
    if (request !== authorView.request) return;
    filter.disabled = false;
    status.replaceChildren(MaterialUI.errorNotice("纹饰分析中断", error),
      toolButton("重试", null, () => scanGeneration(rows, inputs, request)));
  }
}

async function selectLivery(row) {
  const request = ++authorView.detailRequest;
  authorView.selected = row;
  byId("author-selection").hidden = !row;
  byId("author-change").disabled = true;
  byId("author-undo").hidden = true;
  byId("author-undo").disabled = true;
  message("author-selected-error", "");
  if (!row) {
    byId("author-selected").replaceChildren();
    return;
  }
  byId("author-selected").replaceChildren(node("h2", liveryLabel(row.name)), details([
    ["车型", carLabel(row)], ["作者", authorLabel(row.author)], ["目录", row.directory],
  ]));
  try {
    const detail = await api("author/detail", {...authorInputs(), target: row.id});
    if (request !== authorView.detailRequest) return;
    authorView.detail = detail;
    byId("author-selected").append(details([
      ["header 身份字段", detail.identity ?? "无法读取"],
      ["C_livery 身份字段", detail.body_identity ?? "无法读取"],
    ]));
    const errors = Object.entries(detail.errors)
      .filter(([field]) => field !== "thumbnail" && field !== "author")
      .map(([field, error]) => `${field}（${error}）`);
    byId("author-change").disabled = !detail.editable || !authorView.session;
    byId("author-undo").hidden = !detail.undoable;
    byId("author-undo").disabled = !detail.editable;
    message("author-selected-error", errors.join("\n"), true);
  } catch (error) {
    if (request === authorView.detailRequest) message("author-selected-error", error, true);
  }
}

function rowIssues(row) {
  return [...new Set([...row.author_issues, ...MaterialUI.authorIssues(row.diagnostics)])];
}

function matchesIssue(row, issue) {
  const d = row.diagnostics;
  if (!issue) return rowIssues(row).length > 0;
  if (issue === "name") return d?.name_missing;
  if (issue === "different") return d?.same === false;
  if (issue === "unreadable" && row.read_error) return true;
  return d?.header === issue || d?.body === issue;
}

function renderLiveries(selection = authorView.selected?.id) {
  if (!authorView.data) return;
  const query = byId("author-filter").value.trim().toLocaleLowerCase();
  const errorsOnly = byId("author-errors-only").checked;
  const issue = byId("author-issue").value;
  const generation = byId("author-generation").value;
  byId("author-issue-field").hidden = !errorsOnly;
  const rows = authorView.data.rows.filter(row =>
    (!errorsOnly || matchesIssue(row, issue)) && (!generation || row.generation?.status === generation)
    && [row.name, row.car, row.carid, row.author, row.directory]
      .some(value => String(value ?? "").toLocaleLowerCase().includes(query)));
  const total = Math.max(1, Math.ceil(rows.length / pageSize));
  authorView.page = Math.max(0, Math.min(authorView.page, total - 1));
  const start = authorView.page * pageSize;
  const visible = rows.slice(start, start + pageSize);
  const selected = visible.find(row => row.id && row.id === selection) || null;
  if (selected !== authorView.selected) selectLivery(selected);
  byId("author-count").textContent = rows.length
    ? `共 ${rows.length} 条涂装${total > 1 ? `（第 ${authorView.page + 1} / ${total} 页）` : ""}`
    : authorView.data.rows.length ? "无匹配涂装" : "存档没有涂装";
  byId("author-pages").hidden = total < 2;
  byId("author-prev").disabled = !authorView.page;
  byId("author-next").disabled = authorView.page + 1 === total;
  const list = byId("author-rows");
  list.replaceChildren();
  authorView.badges = new Map();
  const inputs = authorInputs();
  for (const row of visible) {
    const item = node("li", undefined, "tool-row");
    const caption = node("label", undefined, "tool-choice");
    const radio = node("input");
    radio.type = "radio";
    radio.name = "saved-livery";
    radio.disabled = !row.id;
    radio.checked = row.id && row.id === authorView.selected?.id;
    radio.addEventListener("change", () => selectLivery(row));
    const copy = MaterialUI.liverySummary(row, {
      name: liveryLabel(row.name), model: carLabel(row), author: authorLabel(row.author),
    });
    authorView.badges.set(row, copy.querySelector(".livery-generation"));
    const issues = rowIssues(row);
    if (!row.id) copy.append(node("span", row.directory, "muted"));
    caption.append(radio, rowThumbnail(row, inputs), copy);
    const view = toolButton("查看元数据", null, () => showLiveryMetadata(row, view));
    view.setAttribute("aria-haspopup", "dialog");
    view.disabled = !row.id;
    item.append(caption, view);
    if (issues.length === 1) item.append(node("span", issues[0], "field-error"));
    else if (issues.length > 1) {
      const reasons = MaterialUI.errorDetails(issues[0], issues.slice(1).join("\n"));
      reasons.open = errorsOnly && Boolean(issue);
      item.append(reasons);
    }
    list.append(item);
  }
}

function rowThumbnail(row, inputs) {
  const media = node("span", "无缩略图", "author-thumb");
  if (!row.thumbnail) return media;
  const image = node("img");
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.addEventListener("error", () => { media.textContent = "缩略图加载失败"; }, {once: true});
  image.src = "api/author/thumbnail?" + new URLSearchParams({...inputs, target: row.id});
  media.replaceChildren(image);
  return media;
}

function liveryThumbnail({save, save_copy, target}, name, error) {
  const section = node("div", undefined, "tool-thumb");
  if (error) {
    section.append(MaterialUI.errorDetails("缩略图读取失败", error));
  } else {
    const image = node("img");
    image.alt = liveryLabel(name) + "的缩略图";
    image.addEventListener("error", () => image.replaceWith(MaterialUI.thumbnailFailure(image.src, liveryLabel(name) + " / bigThumb.webp")), {once: true});
    image.src = "api/author/thumbnail?" + new URLSearchParams({save, save_copy, target});
    section.append(image);
  }
  return section;
}

async function showLiveryMetadata(row, origin) {
  const body = toolDialogBody("涂装元数据", "关闭", origin);
  const status = node("div", "正在读取元数据…");
  status.setAttribute("role", "status");
  body.append(status);
  const inputs = {...authorInputs(), target: row.id};
  try {
    const detail = await api("author/detail", inputs);
    if (!toolDialog.open || !body.isConnected) return;
    const errors = detail.errors;
    const fields = details([
      ["车型", carLabel(row)], ["涂装名", liveryLabel(detail.name)], ["目录", detail.path],
      ["作者显示名", authorLabel(detail.author)],
      ["header 作者身份字段", detail.identity ?? "无法读取"],
      ["C_livery 作者身份字段", detail.body_identity ?? "无法读取"],
      ["header 车辆 ID", detail.header_carid], ["正文车辆 ID", detail.body?.carid],
      ["列表扫描时相同正文", row.other_identical_bodies == null ? "无法核对" : "另有 " + row.other_identical_bodies + " 份"],
      ...MaterialUI.metadataRows(detail),
    ]);
    fields.className = "tool-metadata";
    body.replaceChildren(liveryThumbnail(inputs, detail.name, errors.thumbnail), fields, MaterialUI.metadataExtras(detail));
    const warnings = MaterialUI.metadataIssues(detail);
    if (warnings.length) body.prepend(MaterialUI.errorDetails("需要核对", warnings.join("\n")));
    const issues = Object.entries(errors).filter(([key, reason]) => key !== "thumbnail" && reason);
    if (issues.length) body.append(MaterialUI.errorDetails("元数据读取异常", issues.map(([key, reason]) => `${key}：${reason}`).join("\n")));
  } catch (error) {
    status.replaceChildren(MaterialUI.errorNotice("涂装元数据读取失败", error));
  }
}

async function chooseSaveAuthor() {
  const row = authorView.selected;
  if (!row || state.running || byId("author-change").disabled) return;
  const body = toolDialogBody("修改作者", "取消", byId("author-change"));
  const status = node("div", "正在读取存档作者…");
  status.setAttribute("role", "status");
  body.append(status);
  try {
    const {authors, failures} = await api("author/authors", authorInputs());
    if (!toolDialog.open || !body.isConnected) return;
    let selected = null;
    const preview = toolButton("预览", "核对将写入的作者显示名、身份字段和全量备份范围", () => {
      if (selected) previewAuthor(row, "change", selected);
    }, "primary");
    preview.disabled = true;
    const detail = authorView.detail;
    body.replaceChildren(authorValues("当前作者", {name: detail.author, identity: detail.identity,
      body_identity: detail.body_identity}), MaterialUI.authorEditor(authors, {name: detail.author}, author => {
      selected = author;
      preview.disabled = !author;
    }));
    if (failures.length) {
      const skipped = node("details", undefined, "inset");
      const list = node("ul", undefined, "tool-file-list");
      for (const item of failures) list.append(node("li", `${item.path}\n${item.reason}`));
      skipped.append(node("summary", `${failures.length} 个作者来源无法读取`), list);
      body.append(skipped);
    }
    const actions = node("div", undefined, "ui-action-row ui-dialog-actions");
    actions.append(preview);
    body.append(actions);
    body.querySelector("input[name='author-scope']:checked")?.focus();
  } catch (error) {
    status.replaceChildren(MaterialUI.errorNotice("存档作者列表读取失败", error));
  }
}

function authorValues(title, values) {
  const column = node("section", undefined, "inset author-values no-margin");
  column.append(node("h3", title), details([
    ["作者显示名", authorLabel(values.name)], ["header 作者身份字段", values.identity],
    ["C_livery 作者身份字段", values.body_identity],
  ]));
  return column;
}

async function previewAuthor(row, action, author) {
  const undo = action === "undo";
  if (!row || row !== authorView.selected || state.running || byId(undo ? "author-undo" : "author-change").disabled) return;
  const body = toolDialogBody(undo ? "撤销作者修改预览" : "作者修改预览", "取消",
    byId(undo ? "author-undo" : "author-change"));
  const status = node("div", "正在校验涂装和作者身份…");
  status.setAttribute("role", "status");
  body.append(status);
  const inputs = {...authorInputs(), target: row.id, action, author, session: authorView.session?.id};
  try {
    const plan = await api("author/preview", inputs);
    if (!toolDialog.open || !body.isConnected) return;
    const compare = node("div", undefined, "tool-compare");
    compare.append(authorValues("当前值", plan.before), authorValues(undo ? "撤销后的值" : "目标值", plan.after));
    const target = node("div", undefined, "tool-preview-target");
    target.append(liveryThumbnail(inputs, plan.name), details([
      ["目标涂装", liveryLabel(plan.name)], ["车型", carLabel(row)], ["目标目录", plan.target],
      [plan.save_is_copy ? "全量备份范围（ContainersRoot 副本）" : "全量备份范围（整个账号）", plan.backup_scope],
      ["本次全量备份位置", plan.backup_manifest],
    ]));
    body.replaceChildren(target, compare);
    if (plan.no_change) {
      body.append(node("p", "作者信息已一致。", "ui-notice"));
      return;
    }
    const actions = node("div", undefined, "ui-action-row ui-dialog-actions");
    actions.append(toolButton(undo ? "确认撤销" : "确认修改",
      undo ? "校验当前文件并还原上次修改前的作者字段" : "使用本次全量备份，校验当前文件并写入作者字段",
      () => runAuthor({...inputs, id: plan.id, token: plan.token}), "primary"));
    body.append(actions);
  } catch (error) {
    status.replaceChildren(MaterialUI.errorNotice("作者修改预览失败", error));
  }
}

function runAuthor(request) {
  const {id, action, save, save_copy, session} = request;
  return submitJob({id, action, save, save_copy, session, mode: "author"}, request);
}

function showAuthorJob(context, job) {
  const {count, total} = job.progress || {};
  const progress = count === undefined ? "" : `（${count} / ${total} 个文件）`;
  const phase = {
    backup: "正在全量备份", verify: context.action === "open" ? "正在校验存档" : "正在校验存档与作者字段",
    write: "正在提交并回读涂装",
  }[job.phase] || "正在处理作者任务";
  byId("author-progress").hidden = false;
  message("author-status", phase + progress + "…");
}

async function finishAuthorJob(context, job) {
  try {
    const failed = job.status === "error";
    const opening = context.action === "open";
    if (opening && failed) {
      if (job.field === "save") {
        message("author-status", "");
        fieldError("author-save", job.error);
      } else message("author-status", job.error, true);
      return;
    }
    let outcome = failed ? job.error : context.action === "undo" ? "已撤销上次作者修改。" : "作者已修改。";
    if (opening) {
      authorView.session = job.result;
      outcome = "本次全量备份已校验。";
      if (job.result.recovery) {
        const recovered = job.result.recovery.phase === "done"
          ? "已完成上次中断的作者操作。" : "上次作者操作已中止，原涂装已保留。";
        outcome = recovered + outcome;
      }
    } else if (!authorView.session && context.session) {
      try {
        const original = await requestJob("job/" + encodeURIComponent(context.session), context.session);
        if (original.mode === "author" && original.status === "done" && original.result.backup_manifest) {
          authorView.session = original.result;
        }
      } catch {
        // A completed write stays completed even if its backup session can no longer be opened.
      }
    }
    if (authorView.session) await loadSavedLiveries(outcome, failed);
    else {
      message("author-status", outcome, failed);
      byId("author-status").append(node("p", "请重新读取并备份存档，核对当前作者字段。"));
    }
  } finally {
    toolBusy("author", false);
    if (job.field === "save") byId("author-save").focus();
  }
}

function readAuthorSave() {
  if (state.running) return;
  if (authorView.session) return loadSavedLiveries();
  const id = "author-" + crypto.randomUUID().replaceAll("-", "");
  return runAuthor({...authorInputs(), action: "open", id});
}

function formatBytes(size, {exact = false} = {}) {
  if (size == null) return "大小未知";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let scaled = size;
  let index = 0;
  while (scaled >= 1024 && index < units.length - 1) {
    scaled /= 1024;
    index += 1;
  }
  const bytes = new Intl.NumberFormat().format(size) + " B";
  return index ? `${scaled.toLocaleString(undefined, {maximumFractionDigits: 2})} ${units[index]}${exact ? `（${bytes}）` : ""}` : bytes;
}

const cacheGroups = {
  backup: {title: "备份", impact: "所选全量备份将无法再用于全量恢复。"},
  staging: {title: "暂存", impact: "所选批次的解包候选、审核决定和批次记录将删除。依赖该批次的重开和恢复入口将受影响。"},
};
const cacheStatus = {ready: "可删除", busy: "正在使用", invalid: "无法删除", partial: "删除未完成"};
const deletable = item => item.status === "ready" || item.status === "partial";

function objectType(item) {
  if (item.kind === "staging") return item.layout === "batch" ? "暂存批次" : "未识别的暂存目录";
  if (item.layout === "legacy") return "旧版账号全量备份";
  if (item.layout !== "snapshot") return "未识别的备份目录";
  if (item.author === undefined) return "全量备份快照";
  return item.author ? "作者修改全量备份" : "批次全量备份";
}

async function loadCache(clearResults = false) {
  if (toolDialog.open && toolDialog.querySelector(".cache-detail")) toolDialog.close();
  const request = ++cacheView.request;
  byId("cache-refresh").disabled = true;
  byId("cache-groups").inert = true;
  if (clearResults) byId("cache-results").replaceChildren();
  message("cache-status", "正在读取缓存目录…");
  try {
    const groups = await api("cache");
    if (request !== cacheView.request) return;
    cacheView.data = groups;
    renderCache();
    message("cache-status", "");
  } catch (error) {
    if (request !== cacheView.request) return;
    byId("cache-groups").replaceChildren();
    message("cache-status", error, true);
  } finally {
    if (request === cacheView.request) {
      byId("cache-refresh").disabled = false;
      byId("cache-groups").inert = state.running;
    }
  }
}

function cacheTotal(items) {
  let bytes = 0, unknown = 0;
  for (const item of items) {
    if (item.size == null) unknown++;
    else bytes += item.size;
  }
  if (!unknown) return formatBytes(bytes);
  if (unknown === items.length) return "大小未知";
  return `已统计 ${formatBytes(bytes)}，另有 ${unknown} 项大小未知`;
}

function cacheTime(item) {
  const time = Date.parse(item.created_at || "");
  return Number.isNaN(time) ? "时间未知" : new Date(time).toLocaleString();
}

function buildCacheTree(files) {
  const root = {path: "", kind: "directory", children: [], size: 0};
  const index = new Map([["", root]]);
  const issues = [];
  for (const {path, kind, size} of files) {
    if (typeof path !== "string" || /[\\:\0]/.test(path) || path.split("/").some(part => !part || part === "." || part === "..") ||
        index.has(path) || !["directory", "file", "link"].includes(kind)) {
      issues.push("路径重复或条目无效：" + path);
      continue;
    }
    const name = path.slice(path.lastIndexOf("/") + 1);
    const bytes = Number.isSafeInteger(size) && size >= 0 ? size : null;
    if (kind === "file" && bytes === null) issues.push("文件大小未知：" + path);
    index.set(path, {path, name, kind, children: [], size: kind === "directory" ? 0 : kind === "file" ? bytes : null});
  }
  for (const entry of index.values()) {
    if (entry === root) continue;
    const parent = index.get(entry.path.substring(0, entry.path.lastIndexOf("/")));
    if (parent?.kind === "directory") parent.children.push(entry);
    else issues.push("父目录缺失或类型错误：" + entry.path);
  }
  // Visit parents before children, then aggregate in reverse order without recursion.
  const directories = [root];
  for (const dir of directories) {
    for (const child of dir.children) if (child.kind === "directory") directories.push(child);
  }
  for (const dir of directories.reverse()) {
    for (const child of dir.children) {
      if (child.kind === "link") continue;
      dir.size = dir.size == null || child.size == null ? null : dir.size + child.size;
    }
    dir.children.sort((a, b) => (b.size ?? -1) - (a.size ?? -1) || a.name.localeCompare(b.name));
  }
  return {root, issues};
}

function cachePath(label, path) {
  const line = node("div", undefined, "cache-path");
  const copy = toolButton("复制", null, async () => {
    try {
      await navigator.clipboard.writeText(path);
      feedback.textContent = "已复制";
    } catch {
      feedback.textContent = "复制失败，请手动复制路径";
    }
  });
  copy.setAttribute("aria-label", "复制" + label);
  const feedback = node("span");
  feedback.setAttribute("role", "status");
  line.append(node("span", label), node("span", path), copy, feedback);
  return line;
}

function cacheSize(size) {
  const text = node("span", formatBytes(size), "cache-size");
  text.title = formatBytes(size, {exact: true});
  return text;
}

function cacheTreeTable(root, total) {
  const table = node("table", undefined, "cache-tree");
  table.setAttribute("aria-label", "文件与目录占用");
  const header = table.createTHead().insertRow();
  for (const title of ["名称", "大小", "占用比例"]) header.append(node("th", title));
  const body = table.createTBody();
  const icons = {directory: "folder", file: "description", link: "link"};

  function branch(directory, depth, after) {
    const more = node("tr");
    const next = toolButton("显示更多", null, appendFiles);
    more.insertCell().colSpan = 3;
    more.cells[0].append(next);
    if (after) after.after(more);
    else body.append(more);
    let shown = 0;
    function appendFiles() {
      const focused = document.activeElement === next;
      let first;
      for (const entry of directory.children.slice(shown, shown + 100)) {
        const row = node("tr");
        row.dataset.depth = depth;
        first ||= row;
        const line = node("div", undefined, "cache-node");
        line.style.setProperty("--depth", depth);
        line.title = entry.path;
        if (entry.children.length) {
          const arrow = MaterialUI.icon("chevron_right");
          const toggle = toolButton("", null, () => {
            const open = toggle.getAttribute("aria-expanded") === "true";
            if (open) {
              while (Number(row.nextElementSibling?.dataset.depth) > depth) row.nextElementSibling.remove();
            } else branch(entry, depth + 1, row);
            toggle.setAttribute("aria-expanded", String(!open));
          }, "transparent cache-toggle");
          toggle.append(arrow);
          toggle.setAttribute("aria-label", entry.path);
          toggle.setAttribute("aria-expanded", "false");
          line.append(toggle);
        }
        const name = node("span", entry.name);
        name.setAttribute("aria-label", ({file: "文件", directory: "目录", link: "链接"})[entry.kind] + " " + entry.path);
        line.append(MaterialUI.icon(icons[entry.kind]), name);
        row.insertCell().append(line);
        row.insertCell().append(entry.kind === "link" ? "—" : cacheSize(entry.size));
        const share = row.insertCell();
        if (total > 0 && entry.size != null) {
          const percent = entry.size / total * 100;
          const bar = node("span", undefined, "cache-bar");
          bar.setAttribute("aria-hidden", "true");
          bar.style.setProperty("--share", percent + "%");
          const value = percent > 0 && percent < .1 ? "<0.1%" : percent.toFixed(1) + "%";
          share.append(bar, node("span", value, "cache-percent"));
        } else share.textContent = "—";
        more.before(row);
        shown++;
      }
      if (shown === directory.children.length) more.remove();
      if (focused && first) {
        first.tabIndex = -1;
        first.focus();
      }
    }
    more.dataset.depth = depth;
    appendFiles();
  }
  branch(root, 0);
  return table;
}

async function showCacheDetail(item, origin) {
  const body = toolDialogBody(objectType(item) + "详情", "关闭", origin);
  body.className = "cache-detail";
  const request = cacheView.request;
  const current = () => request === cacheView.request && toolDialog.open && body.isConnected;
  const retry = toolButton("重新读取", null, () => showCacheDetail(item, origin));
  const loading = node("p", "正在读取内部文件…");
  loading.setAttribute("role", "status");
  body.append(loading);
  try {
    const result = await api("cache/detail", {kind: item.kind, id: item.id});
    if (!current()) return;
    const {root, issues} = buildCacheTree(result.files);
    if (root.size !== result.size) issues.push("文件合计与对象大小不一致");
    const complete = !issues.length && !result.reason && result.status === "ready" && result.size != null;
    const facts = node("div", undefined, "cache-summary");
    facts.append(node("strong", cacheTime(result)), cacheSize(result.size), node("span", cacheStatus[result.status]));
    body.replaceChildren(facts, node("p", (item.kind === "backup" ? "备份 " : "批次 ") + result.name, "muted"),
      node("p", "对象 ID " + result.id, "muted"), cachePath("路径", result.path));
    if (result.account) body.append(cachePath("账号目录", result.account));
    if (result.reason) body.append(MaterialUI.errorDetails("缓存对象异常", result.reason));
    if (issues.length) body.append(MaterialUI.errorDetails("文件统计不完整", issues.join("\n")));
    if (!complete) body.append(node("p", "无法确认完整占用，暂不显示比例。", "muted"), retry);
    else if (result.size) body.append(node("p", "占用比例以整个对象的普通文件总大小为准。", "muted"));
    if (root.children.length) body.append(cacheTreeTable(root, complete ? result.size : null));
    else if (complete) body.append(node("p", "目录为空", "ui-empty"));
  } catch (error) {
    if (current()) body.replaceChildren(MaterialUI.errorNotice("内部文件读取失败", error), retry);
  }
}


function renderCache() {
  const container = byId("cache-groups");
  container.replaceChildren();
  for (const [kind, labels] of Object.entries(cacheGroups)) {
    const group = cacheView.data[kind];
    const section = node("section", undefined, "ui-panel home-panel cache-section");
    const heading = node("h3", labels.title);
    heading.id = "cache-" + kind + "-title";
    section.setAttribute("aria-labelledby", heading.id);
    const selectable = group.items.filter(deletable);
    const summary = node("div", undefined, "cache-summary");
    function metric(label, value) {
      const block = node("div");
      block.append(node("span", label, "muted"), node("strong", value));
      return block;
    }
    const title = node("div", undefined, "cache-heading");
    title.append(heading, node("span", group.error ? "读取不完整" : group.items.length + (kind === "backup" ? " 个备份" : " 个批次"), "muted"));
    summary.append(metric("总占用", group.error ? "统计不完整" : cacheTotal(group.items)),
      metric("可清理空间", group.error ? "暂不可清理" : cacheTotal(selectable)));
    section.append(title, summary, cachePath("根目录", group.root));
    if (group.error) section.append(MaterialUI.errorDetails(labels.title + "目录读取失败", group.error));
    const chosen = new Set(selectable.map(item => item.id).filter(key => cacheView.selected[kind].has(key)));
    cacheView.selected[kind] = chosen;
    const checks = new Map();
    const selectAll = toolButton("全选可删除项", null, () => {
      for (const item of selectable) chosen.add(item.id);
      update();
    });
    const clear = toolButton("取消选择", null, () => {
      chosen.clear();
      update();
    });
    const remove = toolButton("删除所选项", null, () => previewCache(kind, remove), "border text-danger");
    remove.setAttribute("aria-haspopup", "dialog");
    const count = node("span", undefined, "muted");
    count.setAttribute("role", "status");
    const actions = node("div", undefined, "ui-action-row cache-actions");
    actions.append(selectAll, clear, count, remove);
    section.append(actions);
    const list = node("ul", undefined, "tool-list cache-list");
    const columns = node("li", undefined, "cache-columns muted");
    columns.append(node("span", kind === "backup" ? "备份" : "暂存批次"), node("span", "大小"), node("span", "状态"));
    list.append(columns);
    const time = item => Number.isNaN(Date.parse(item.created_at)) ? -Infinity : Date.parse(item.created_at);
    const items = [...group.items].sort((a, b) => time(b) - time(a) || a.name.localeCompare(b.name));
    for (const item of items) {
      const row = node("li", undefined, "cache-row");
      const caption = node("label", undefined, "tool-choice");
      const check = node("input");
      check.type = "checkbox";
      check.disabled = !deletable(item);
      check.addEventListener("change", () => {
        if (check.checked) chosen.add(item.id);
        else chosen.delete(item.id);
        update();
      });
      checks.set(item.id, check);
      const copy = node("span");
      const when = cacheTime(item);
      const title = kind === "staging" && item.layout === "batch" ? when : objectType(item) + " " + when;
      const status = node("span", cacheStatus[item.status], item.status === "ready" ? "muted" : "ui-badge");
      status.dataset.tone = ({busy: "warning", invalid: "error", partial: "warning"})[item.status] || "";
      const name = node("span", item.name, "muted");
      name.title = item.name;
      copy.append(node("strong", title), name);
      caption.append(check, copy);
      const view = toolButton("详情", null, () => showCacheDetail(item, view));
      view.setAttribute("aria-label", "详情 " + item.name);
      view.setAttribute("aria-haspopup", "dialog");
      row.append(caption, cacheSize(item.size), status, view);
      list.append(row);
    }
    if (group.items.length) section.append(list);
    else if (!group.error) section.append(node("p", "暂无缓存", "ui-empty"));
    container.append(section);

    function selectedSize() {
      const items = selectable.filter(item => chosen.has(item.id));
      return (items.every(item => item.size != null) ? "共 " : "") + cacheTotal(items);
    }

    function update() {
      for (const [key, check] of checks) check.checked = chosen.has(key);
      selectAll.disabled = !selectable.length || chosen.size === selectable.length;
      clear.disabled = !chosen.size;
      remove.disabled = !chosen.size || Boolean(group.error);
      count.textContent = chosen.size ? `已选 ${chosen.size} 项，${selectedSize()}` : "未选择项目";
    }
    update();
  }
}

async function previewCache(kind, origin) {
  const body = toolDialogBody("核对删除范围", "取消", origin);
  const status = node("div", "正在核对所选对象…");
  status.setAttribute("role", "status");
  body.append(status);
  const ids = [...cacheView.selected[kind]];
  try {
    const result = await api("cache/preview", {kind, ids});
    if (!toolDialog.open || !body.isConnected) return;
    const list = node("ul", undefined, "tool-file-list");
    for (const item of result.items) {
      const row = node("li");
      row.append(node("strong", item.name), details([["类型", objectType(item)], ["大小", formatBytes(item.size, {exact: true})],
        ["路径", item.path], ["账号目录", item.account]]));
      list.append(row);
    }
    const actions = node("div", undefined, "ui-action-row ui-dialog-actions");
    actions.append(toolButton(kind === "backup" ? "删除备份" : "删除暂存批次", null,
      () => deleteCache({kind, ids, token: result.token}), "border text-danger"));
    const impact = node("p", cacheGroups[kind].impact, "ui-notice");
    impact.dataset.tone = "warning";
    body.replaceChildren(details([["本次删除", `${result.count} 项`], ["合计大小", formatBytes(result.size, {exact: true})]]),
      impact, list, actions);
  } catch (error) {
    status.replaceChildren(MaterialUI.errorNotice("删除范围核对失败", error));
  }
}

async function deleteCache(request) {
  if (state.running) return;
  toolBusy("cache", true);
  toolDialog.close();
  message("cache-status", "正在逐项删除…");
  byId("cache-status").focus();
  const results = byId("cache-results");
  results.replaceChildren();
  try {
    const result = await api("cache/delete", request);
    const list = node("ul", undefined, "tool-file-list cache-results-list");
    for (const item of result.items) {
      const removed = formatBytes(item.removed_bytes, {exact: true});
      const status = item.status === "deleted" ? "已删除" : "删除失败";
      const row = node("li");
      const badge = node("span", status, "ui-badge");
      badge.dataset.tone = item.status === "deleted" ? "success" : "error";
      const heading = node("div", undefined, "cache-result-heading");
      heading.append(badge, node("strong", objectType(item)), node("span", "已删除大小 " + removed));
      row.append(heading);
      if (item.reason) row.append(MaterialUI.errorDetails("删除失败原因", item.reason));
      row.append(node("div", item.path, "cache-result-path"));
      list.append(row);
    }
    const summary = node("div", undefined, "ui-notice");
    summary.setAttribute("role", "status");
    summary.dataset.tone = result.deleted === result.items.length ? "success" : "warning";
    summary.append(details([["已删除", `${result.deleted} / ${result.items.length} 项`], ["已统计空间", formatBytes(result.size, {exact: true})]]), list);
    results.replaceChildren(summary);
    await loadCache();
  } catch (error) {
    await loadCache();
    message("cache-status", error, true);
  } finally {
    toolBusy("cache", false);
  }
}

function openToolPage(page) {
  if (page === "cache") {
    loadCache(true);
    return;
  }
  prepareAuthorPage();
  if (authorInputs().save) readAuthorSave();
}

function clearAuthorSave() {
  authorView.request += 1;
  authorView.session = null;
  authorView.data = null;
  authorView.badges?.clear();
  byId("author-generation").value = "";
  authorView.page = 0;
  selectLivery(null);
  byId("author-list-panel").hidden = true;
  byId("author-form").querySelector("button[type='submit']").disabled = false;
  message("author-status", "");
}

function prepareAuthorPage() {
  if (!authorView.entered) {
    configureSave("author-");
    authorView.entered = true;
  }
  clearAuthorSave();
}

function restoreAuthorPage(context) {
  prepareAuthorPage();
  byId("author-save").value = context.save || "";
  byId("author-save-copy").checked = Boolean(context.save_copy);
  show("author");
}

const saveFields = byId("save-fields").cloneNode(true);
saveFields.querySelector("#save-field").replaceChildren();
for (const field of [saveFields, ...saveFields.querySelectorAll("[id]")]) field.id = "author-" + field.id;
for (const label of saveFields.querySelectorAll("[for]")) label.htmlFor = "author-" + label.htmlFor;
for (const control of saveFields.querySelectorAll("[data-tooltip]")) MaterialUI.withHelp(control, control.dataset.tooltip);
saveFields.querySelector("#author-save-field").append(
  pathField("author-save", "ContainersRoot 目录", "directory", "author-status"));
byId("author-save-control").append(saveFields);
byId("author-detected-save").addEventListener("change", event => {
  selectDetectedSave(event, "author-");
  clearAuthorSave();
});
byId("author-form").addEventListener("input", event => {
  if (event.target.id !== "author-detected-save") clearAuthorSave();
});
byId("author-form").addEventListener("submit", event => {
  event.preventDefault();
  readAuthorSave();
});
function filterLiveries() {
  authorView.page = 0;
  renderLiveries();
}
byId("author-filters").append(MaterialUI.generationFilter("author-generation", filterLiveries));
for (const filter of ["author-filter", "author-errors-only", "author-issue"]) {
  byId(filter).addEventListener("input", filterLiveries);
}
byId("author-prev").addEventListener("click", () => { authorView.page -= 1; renderLiveries(); });
byId("author-next").addEventListener("click", () => { authorView.page += 1; renderLiveries(); });
byId("author-change").addEventListener("click", chooseSaveAuthor);
byId("author-undo").addEventListener("click", () => previewAuthor(authorView.selected, "undo"));
byId("cache-refresh").addEventListener("click", () => loadCache(true));
