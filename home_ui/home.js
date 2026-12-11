"use strict";

const byId = id => document.getElementById(id);
const titles = {
  full: "新建导入批次", unpack: "仅解包", dedupe: "解包并查重", dedupe_existing: "为已有批次查重",
};
const startLabels = {
  full: "开始全量备份", unpack: "开始解包", dedupe: "开始解包并查重", dedupe_existing: "开始查重",
};
const stages = {
  unpacked: "仅解包", dedupe_pending: "查重中断", batch: "同批审核", save: "存档审核",
  metadata: "元数据预览", import: "导入与恢复", invalid: "批次记录有误",
};
const stageTones = {unpacked: "", dedupe_pending: "warning", invalid: "error"};
const phases = {validate: "校验路径", backup: "全量备份", unpack: "解包", dedupe: "精确查重", review: "打开审核"};
const pages = ["landing", "tools", "continue", "batch", "settings", "job", "author", "cache"];
const modeNav = {full: "full", unpack: "tools", dedupe: "tools", dedupe_existing: "continue", open: "continue"};
const pageControls = document.querySelectorAll("[data-page]");
const navControls = byId("workbench-nav").querySelectorAll("button");
const recentDates = new Intl.DateTimeFormat("zh-CN", {dateStyle: "medium", timeStyle: "short"});
const batchPathFields = ["source", "staging", "backup", "save"];
const jobStorage = "fh6-active-job";
const state = {home: null, page: "landing", mode: null, batch: null, confirmation: null, running: false};
let pathCheck = 0;
let inspectionRequest = 0;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, onClick, className = "border") {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", onClick);
  return element;
}

function link(text, href, className = "button") {
  const element = node("a", text, className);
  element.href = href;
  return element;
}

const errorTitles = {
  "load-error": "概览加载失败", "batch-error": "批次操作失败", "manifest-error": "批次清单读取失败",
  "settings-message": "设置操作失败", "author-status": "存档作者操作失败", "cache-status": "缓存操作失败",
  "author-car-error": "车型名称读取失败", "author-selected-error": "所选涂装读取异常",
  "job-status": "批次任务异常", "warning": "设置读取异常",
};

function message(id, text, isError = false, title = errorTitles[id]) {
  const element = byId(id);
  if (text && isError) element.replaceChildren(MaterialUI.errorDetails(title, text));
  else if (element.textContent !== (text || "")) element.textContent = text || "";
  element.hidden = !text;
  element.classList.toggle("message-error", isError);
  if (id === "settings-message") element.dataset.tone = text && !isError ? "success" : "";
}

function readPath(input) {
  const value = input.value.trim();
  return value.startsWith('"') && value.endsWith('"') ? value.slice(1, -1) : value;
}

function details(values) {
  const list = node("dl");
  for (const [label, value] of values) {
    if (value !== undefined && value !== null && value !== "") list.append(node("dt", label), node("dd", value));
  }
  return list;
}

async function api(route, data) {
  const response = await MaterialUI.request("api/" + route, data === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  return MaterialUI.readJSON(response);
}

function show(page) {
  state.page = page;
  for (const id of pages) byId(id).hidden = id !== page;
  updateNavigation();
  byId(page + "-title")?.focus();
}

function updateNavigation() {
  const {page, mode, running, home} = state;
  const active = page === "batch" || page === "job" ? modeNav[mode]
    : page === "author" || page === "cache" ? "tools" : page;
  for (const control of navControls) {
    if ((control.dataset.page || "landing") === active) control.setAttribute("aria-current", "page");
    else control.removeAttribute("aria-current");
  }
  for (const control of pageControls) control.disabled = running || !home;
  byId("home").disabled = running || !home;
}

function pathField(id, label, kind, errorId, help) {
  const group = node("div", undefined, "form-field");
  const caption = node("label", label);
  const row = node("div", undefined, "path-row");
  const field = node("div", undefined, "field border path-input");
  const input = node("input");
  const error = node("div", "", "field-error");
  caption.htmlFor = input.id = id;
  error.id = id + "-field-error";
  error.hidden = true;
  input.setAttribute("aria-describedby", error.id);
  input.type = "text";
  input.spellcheck = false;
  input.autocomplete = "off";
  if (help) {
    caption.dataset.tooltip = help;
    MaterialUI.withHelp(input, help);
  }
  input.addEventListener("input", () => fieldError(id, ""));
  const browse = button("浏览…", async () => {
    browse.disabled = true;
    try {
      const result = await api("pick", {kind, initial: readPath(input)});
      if (result.path) {
        input.value = result.path;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        if (id === "manifest") await inspect();
      }
    } catch (failure) {
      message(errorId, failure.message, true, "无法选择" + label);
    } finally {
      browse.disabled = false;
      input.focus();
    }
  });
  browse.classList.add("ui-action");
  browse.setAttribute("aria-label", "浏览" + label);
  field.append(input);
  row.append(field, browse);
  group.append(caption, row, error);
  return group;
}

function fieldError(id, text) {
  const input = byId(id);
  if (!input || !byId(id + "-field-error")) return false;
  const error = byId(id + "-field-error");
  error.replaceChildren();
  if (text) error.append(MaterialUI.errorDetails((input.labels?.[0]?.textContent || "路径") + "校验失败", text));
  error.hidden = !text;
  input.setAttribute("aria-invalid", String(Boolean(text)));
  return true;
}

function batchError(error) {
  const attached = error.field && !byId(error.field)?.closest("[hidden]") && fieldError(error.field, error.message);
  message("batch-error", attached ? "" : error.message, true);
  if (attached) byId(error.field).focus();
}

function invalidatePreview() {
  pathCheck += 1;
  state.confirmation = null;
  byId("preview").hidden = true;
  byId("start").hidden = true;
  const control = byId("preview-button");
  control.disabled = false;
  control.classList.add("primary");
  control.classList.remove("border");
  previewStatus("核对路径后显示处理范围。");
}

function previewStatus(text, busy = false) {
  byId("preview-status").hidden = !text;
  byId("preview-progress").hidden = !busy;
  byId("preview-status-icon").hidden = busy;
  byId("preview-status-text").textContent = text;
}

function configureSave(prefix = "") {
  const {saves, checked, detection_errors = []} = state.home;
  const field = name => byId(prefix + name);
  const select = field("detected-save");
  select.replaceChildren(new Option("请选择存档", ""));
  saves.forEach((save, index) => {
    const modified = new Date(save.modified_at * 1000).toLocaleString();
    select.append(new Option(`${save.account}（${modified}） ${save.path}`, String(index)));
  });
  field("save-candidates").hidden = saves.length < 2;
  field("save-detection").textContent = saves.length > 1 ? "发现多个存档，请选择或浏览。"
    : saves.length === 1 ? "自动识别到一份存档。" : "自动发现未找到存档。";
  field("checked").hidden = Boolean(saves.length) || !checked.length;
  field("checked").querySelector("ul").replaceChildren(...checked.map(path => node("li", path)));
  field("detection-errors").replaceChildren();
  if (detection_errors.length) field("detection-errors").append(MaterialUI.errorDetails("部分存档位置无法识别", detection_errors.join("\n")));
  field("save").value = saves.length === 1 ? saves[0].path : "";
  field("save-copy").checked = saves.length === 1 && saves[0].copy;
}

function selectDetectedSave(event, prefix = "") {
  const choice = state.home.saves[event.target.value];
  byId(prefix + "save").value = choice?.path || "";
  byId(prefix + "save-copy").checked = Boolean(choice?.copy);
  fieldError(prefix + "save", "");
}

function selectMode(mode) {
  state.mode = mode;
  const existing = mode === "dedupe_existing";
  const values = state.home.settings.values;
  byId("batch-title").textContent = titles[mode];
  byId("start").textContent = startLabels[mode];
  byId("source").value = values.download_root || "";
  byId("staging").value = values.staging_root;
  byId("backup").value = values.backup_root;
  byId("source").closest(".form-field").hidden = existing;
  byId("staging").closest(".form-field").hidden = existing;
  byId("backup").closest(".form-field").hidden = mode !== "full";
  byId("save-fields").hidden = mode === "unpack" || (existing && Boolean(state.batch.save_path));
  const note = byId("batch-path-note");
  note.hidden = !existing;
  note.textContent = existing && state.batch.save_path
    ? "将使用本批的暂存目录和已绑定的存档。" : "为当前批次选择查重用的存档。";
  configureSave();
  for (const field of batchPathFields) fieldError(field, "");
  message("batch-error", "");
  invalidatePreview();
  show("batch");
}

function batchInputs() {
  const mode = state.mode;
  const data = {mode};
  if (mode === "dedupe_existing") data.manifest = state.batch.manifest;
  else {
    data.source = readPath(byId("source"));
    data.staging = readPath(byId("staging"));
  }
  if (mode === "full") data.backup = readPath(byId("backup"));
  if (!byId("save-fields").hidden) {
    data.save = readPath(byId("save"));
    data.save_copy = byId("save-copy").checked;
  }
  return data;
}

async function preview(event) {
  event.preventDefault();
  invalidatePreview();
  const request = pathCheck;
  const data = batchInputs();
  const isCurrent = () => request === pathCheck && state.page === "batch"
    && JSON.stringify(data) === JSON.stringify(batchInputs());
  const control = byId("preview-button");
  control.disabled = true;
  previewStatus("正在核对路径…", true);
  for (const field of batchPathFields) fieldError(field, "");
  message("batch-error", "");
  try {
    const result = await api("preview", data);
    if (!isCurrent()) return;
    const full = state.mode === "full";
    const operationPath = full ? "写入位置" : "查重位置";
    const sameSave = result.save_path === result.save_root;
    byId("preview").replaceChildren(details([
      ["下载目录", result.source], ["暂存目录", result.staging],
      ["所选存档", sameSave ? null : result.save_path],
      [sameSave ? `所选存档与${operationPath}` : operationPath, result.save_root],
      ["全量恢复范围", full ? result.account : null], ["备份目录", full ? result.backup : null],
    ]));
    if (!full && result.save_root) byId("preview").append(node("p", "查重将清理本批暂存中的精确重复项。"));
    byId("preview").hidden = false;
    byId("start").hidden = false;
    state.confirmation = {...data, confirmation: result, id: crypto.randomUUID()};
    previewStatus("");
    control.classList.remove("primary");
    control.classList.add("border");
    byId("start").focus();
  } catch (error) {
    if (isCurrent()) {
      previewStatus("路径核对失败");
      batchError(error);
    }
  } finally {
    if (request === pathCheck) control.disabled = false;
  }
}

function renderRecent(list, entries) {
  list.replaceChildren();
  for (const info of entries) {
    const row = node("li", undefined, "recent-row");
    const directory = info.manifest.split(/[\\/]/).at(-2) || info.manifest;
    const name = directory.replace(/^livery-batch-\d{8}T\d{6}Z-/, "批次 ");
    const title = node("div", undefined, "recent-name");
    title.append(node("strong", name));
    const meta = node("div", undefined, "recent-meta");
    const date = info.created_at ? new Date(info.created_at) : null;
    if (date && Number.isFinite(date.getTime())) {
      const time = node("time", recentDates.format(date));
      time.dateTime = date.toISOString();
      meta.append(time);
    }
    if (info.imported) meta.append(node("span", "有导入记录"));
    if (meta.childElementCount) title.append(meta);
    const stage = node("span", stages[info.stage] || "阶段未知", "ui-badge");
    stage.dataset.tone = stageTones[info.stage] ?? (stages[info.stage] ? "active" : "");
    const open = button("核对批次", () => {
      if (state.page !== "continue") show("continue");
      byId("manifest").value = info.manifest;
      inspect();
    }, "border ui-action compact");
    open.setAttribute("aria-label", "核对" + name);
    const disclosure = info.error
      ? MaterialUI.errorDetails("批次清单读取失败", info.manifest + "\n" + info.error)
      : node("details");
    disclosure.classList.add("recent-disclosure");
    if (!info.error) disclosure.append(node("summary", "批次清单"), details([
      ["清单路径", info.manifest], ["绑定存档", info.save_path],
    ]));
    row.append(title, stage, open, disclosure);
    list.append(row);
  }
  if (state.home.recent_errors?.length) {
    const row = node("li");
    row.append(MaterialUI.errorDetails("部分批次记录无法读取", state.home.recent_errors.join("\n")));
    list.append(row);
  } else if (!entries.length) {
    const empty = node("li", undefined, "ui-empty");
    empty.append(node("span", "暂无批次"));
    list.append(empty);
  }
  list.hidden = false;
}

async function inspect() {
  const request = ++inspectionRequest;
  const input = byId("manifest");
  const value = input.value;
  const isCurrent = () => request === inspectionRequest && state.page === "continue" && value === input.value;
  const panel = byId("inspection-body");
  const submit = byId("manifest-form").querySelector("button[type='submit']");
  submit.disabled = true;
  byId("inspection").hidden = true;
  fieldError("manifest", "");
  message("manifest-error", "");
  message("inspection-status", "正在核对批次…");
  try {
    const result = await api("inspect", {manifest: readPath(input)});
    if (!isCurrent()) return;
    state.batch = result;
    panel.replaceChildren(details([
      ["阶段", stages[result.stage]], ["导入记录", result.imported ? "已有" : null], ["绑定存档", result.save_path],
      ["已处理压缩包", result.archives_scanned], ["候选涂装", result.candidate_count],
      ["处理错误", result.errors.length],
    ]));
    const path = node("details");
    path.append(node("summary", "批次清单"), node("p", result.manifest));
    panel.append(path);
    const allFailed = result.errors.length && !result.candidate_count && !result.imported;
    if (allFailed) panel.append(node("p", "无可用涂装", "ui-notice"));
    if (result.errors.length) panel.append(scanErrors(result.errors));
    if (!allFailed && ["unpacked", "dedupe_pending"].includes(result.stage)) {
      if (result.stage === "dedupe_pending") panel.append(node("p", "查重中断。将使用本批绑定的存档重试。"));
      panel.append(button(result.stage === "unpacked" ? "开始查重" : "继续查重", () => selectMode("dedupe_existing"), "primary ui-action"));
    } else if (!allFailed) {
      const request = {mode: "open", manifest: result.manifest, id: crypto.randomUUID()};
      const actions = node("div", undefined, "ui-action-row history-actions");
      const continueLabel = {batch: "继续审核", save: "继续审核", metadata: "打开元数据预览", import: "打开导入与恢复"};
      actions.append(button(continueLabel[result.stage] || "打开审核", () => startJob(request), "primary ui-action"));
      if (result.imported) {
        actions.append(button("查看导入记录", () => startJob(request, "records"), "border ui-action"),
          button("游戏内位置", () => startJob(request, "locations"), "border ui-action"),
          button("恢复选项", () => startJob(request, "restore"), "border ui-action"));
      }
      panel.append(actions);
    }
    byId("inspection").hidden = false;
    byId("inspection-title").focus();
  } catch (error) {
    if (!isCurrent()) return;
    if (error.field) {
      fieldError("manifest", error.message);
      input.focus();
    } else {
      message("manifest-error", error.message, true);
      byId("manifest-error").focus();
    }
  } finally {
    if (request === inspectionRequest) {
      submit.disabled = false;
      message("inspection-status", "");
    }
  }
}

const settingsGroups = [
  {
    title: "目录与存档",
    paths: [
      ["save_path", "存档目录", "directory", "默认使用的 ContainersRoot 存档目录。"],
      ["download_root", "下载目录", "directory", "新建批次时预填的涂装下载目录。"],
      ["staging_root", "暂存根目录", "directory", "存放解包文件、审核清单和批次记录的目录。"],
      ["backup_root", "备份根目录", "directory", "存放游戏存档全量备份的目录。"],
    ],
  },
  {
    title: "解包与查重",
    numbers: [
      ["unpack_max_mib", "每批解包容量上限", 1, 1048576, "MiB"],
      ["unpack_max_files", "每批解包文件数上限", 1, 1000000, "个"],
      ["unpack_max_depth", "压缩包最大嵌套深度", 1, 16, "层"],
      ["unpack_timeout_seconds", "单次外部解包超时", 1, 3600, "秒"],
      ["similarity_threshold", "纹饰相似度阈值", 0, 100, "%", "达到阈值的同车型涂装会列入同批审核的相似组。"],
    ],
  },
  {
    title: "车型数据",
    paths: [["cars_json", "自定义车型 JSON", "cars_json", "优先使用所选的本地文件。留空时从车型表 CDN 获取名称。"]],
  },
  {
    title: "涂装定位器",
    modes: [
      ["listen", "监听用户输入定位", "用户手动滑动滚轮，程序监听并提示剩余距离"],
      ["simulated", "模拟按键定位", "程序模拟发送方向键自动定位（不推荐）"],
    ],
    numbers: [
      ["key_hold_ms", "定位键按住时间", 1, undefined, "ms"],
      ["key_gap_ms", "定位键间隔", 0, undefined, "ms"],
    ],
  },
];
const settingsPaths = settingsGroups.flatMap(({paths = []}) => paths);
const settingsNumbers = settingsGroups.flatMap(({numbers = []}) => numbers);

function buildSettingsForm() {
  const fields = byId("settings-fields");
  for (const {title, paths = [], numbers = [], modes} of settingsGroups) {
    const category = node("fieldset", undefined, "settings-group");
    category.append(node("legend", title));
    if (modes) {
      const choices = node("div", undefined, "navigation-modes");
      for (const [value, label, description] of modes) {
        const caption = node("label", undefined, "check");
        const input = node("input");
        input.type = "radio";
        input.name = "navigation_mode";
        input.value = value;
        input.checked = value === "listen";
        const copy = node("span");
        copy.append(node("strong", label), node("span", description, "muted"));
        caption.append(input, copy);
        choices.append(caption);
      }
      category.append(choices);
    }
    for (const [field, label, kind, description] of paths) {
      category.append(pathField("setting-" + field, label, kind, "settings-message", description));
      if (field === "cars_json") category.append(byId("cars-cdn-field").content.cloneNode(true));
      if (field === "save_path") {
        const checkbox = node("input");
        checkbox.type = "checkbox";
        checkbox.id = "setting-save_is_copy";
        const caption = node("label", undefined, "check");
        caption.dataset.tooltip = "所选目录是独立的 ContainersRoot 存档副本时启用。";
        caption.append(checkbox, "使用存档副本");
        category.append(caption);
      }
    }
    if (numbers.length) {
      const grid = node("div", undefined, "settings-numbers");
      for (const [field, label, min, max, unit, description] of numbers) {
        const group = node("div", undefined, "form-field");
        const caption = node("label", label);
        const fieldControl = node("div", undefined, "field border settings-number no-margin");
        const input = node("input");
        caption.htmlFor = input.id = "setting-" + field;
        input.type = "number";
        input.required = true;
        input.min = min;
        if (max !== undefined) input.max = max;
        caption.append(node("span", unit, "field-unit muted"));
        fieldControl.append(input);
        group.append(caption, fieldControl);
        if (description) {
          const help = node("p", description, "muted settings-help");
          help.id = input.id + "-help";
          input.setAttribute("aria-describedby", help.id);
          group.append(help);
        }
        grid.append(group);
      }
      category.append(grid);
      if (modes) {
        const simulated = category.querySelector('[value="simulated"]');
        const update = () => {
          grid.hidden = !simulated.checked;
          for (const input of grid.querySelectorAll("input")) input.disabled = grid.hidden;
        };
        category.addEventListener("change", update);
        update();
      }
    }
    fields.append(category);
  }
}

function showSettings() {
  const {values} = state.home.settings;
  byId("setting-cars_cdn_url").value = values.cars_cdn_url ?? "";
  for (const [field] of [...settingsPaths, ...settingsNumbers]) byId("setting-" + field).value = values[field] ?? "";
  byId("setting-save_is_copy").checked = values.save_is_copy;
  const mode = byId("settings-form").elements.navigation_mode;
  mode.value = values.simulated_navigation ? "simulated" : "listen";
  [...mode].find(input => input.checked).dispatchEvent(new Event("change", {bubbles: true}));
  AppearanceSettings.load(values);
}

async function saveSettings(reset = false) {
  const payload = {revision: state.home.settings.revision, reset};
  if (!reset) {
    payload.values = {save_is_copy: byId("setting-save_is_copy").checked,
      simulated_navigation: byId("settings-form").elements.navigation_mode.value === "simulated"};
    Object.assign(payload.values, AppearanceSettings.values());
    payload.values.cars_cdn_url = byId("setting-cars_cdn_url").value.trim() || null;
    for (const [field] of settingsPaths) {
      const input = readPath(byId("setting-" + field));
      if (input || !["staging_root", "backup_root"].includes(field)) payload.values[field] = input || null;
    }
    for (const [field] of settingsNumbers) {
      const input = byId("setting-" + field);
      payload.values[field] = input.disabled ? state.home.settings.values[field] : input.valueAsNumber;
    }
  }
  const form = byId("settings-form");
  const controls = [...form.querySelectorAll("button")];
  controls.forEach(control => control.disabled = true);
  try {
    state.home.settings = await api("settings", payload);
    await MaterialUI.refreshAppearance();
    showSettings();
    message("settings-message", reset ? "已恢复默认设置。" : "设置已保存。");
    await refreshHome();
  } catch (error) {
    message("settings-message", error.message, true);
  } finally {
    controls.forEach(control => control.disabled = false);
  }
}

function historyLink(url, view) {
  const section = {records: "import-records", locations: "game-locations-title", restore: "restore-actions"};
  return url + "?history=1#" + section[view];
}

function showJob(job, view) {
  const active = job.status === "running";
  state.mode = job.mode;
  state.running = active;
  if (state.page !== "job") show("job");
  else updateNavigation();
  const progress = job.progress || {};
  byId("backup-progress").hidden = !active || job.phase !== "backup";
  const order = {
    full: ["validate", "backup", "unpack", "dedupe", "review"],
    unpack: ["validate", "unpack"],
    dedupe: ["validate", "unpack", "dedupe"],
    dedupe_existing: ["validate", "dedupe", "review"],
    open: ["validate", "review"],
  }[job.mode] || ["validate"];
  const index = order.indexOf(job.phase);
  byId("steps").replaceChildren(...order.map((phase, position) => {
    const step = node("li", phases[phase]);
    if (position === index && active) step.setAttribute("aria-current", "step");
    return step;
  }));
  const panel = byId("result");
  panel.replaceChildren();
  if (active) {
    const status = byId("job-status");
    message("job-status", phases[job.phase] + "…");
    const facts = node("div", undefined, "job-facts muted");
    if (progress.count !== undefined) {
      facts.append(node("span", `已处理 ${progress.count} / ${progress.total} ${job.phase === "backup" ? "个文件" : "份候选"}`));
      if (job.phase === "backup" && progress.count === progress.total) facts.append(node("span", "正在校验备份…"));
    } else if (progress.archives !== undefined) {
      facts.append(node("span", `已处理 ${progress.archives} 个压缩包`), node("span", `暂存 ${progress.candidates} 份`),
        node("span", `错误 ${progress.errors} 项`));
    }
    if (facts.childElementCount) status.append(facts);
    return;
  }

  jobStorageAccess("clear");
  if (job.status === "error") {
    message("job-status", job.error, true, phases[job.phase] + "失败");
    if (job.manifest) panel.append(details([["批次清单", job.manifest]]), continueLink(job.manifest));
    else if (job.batch) panel.append(details([["批次位置", job.batch]]));
    return;
  }

  const result = job.result;
  const errors = result.errors || [];
  if (result.review && !errors.length && !result.warning) {
    location.assign(view && result.history ? historyLink(result.review, view) : result.review);
    return;
  }
  message("job-status", errors.length && !result.candidate_count ? "没有可用的候选涂装。" : "批次任务已完成。");
  panel.append(details([
    ["批次清单", result.manifest], ["已处理压缩包", result.archives_scanned],
    ["暂存候选", result.candidate_count], ["查重后保留", result.retained], ["处理错误", errors.length],
  ]));
  if (result.warning) panel.append(MaterialUI.errorDetails("批次任务提醒", result.warning));
  if (errors.length) panel.append(scanErrors(errors));
  const actions = node("div", undefined, "actions");
  if (result.review) actions.append(link("打开审核", result.review, "button primary"));
  if (result.manifest && !result.review) actions.append(continueLink(result.manifest));
  panel.append(actions);
}

function scanErrors(errors) {
  const list = node("ul");
  for (const error of errors) {
    const sources = [error.source_archive, ...(error.nested_archives || []), error.directory_path]
      .filter(part => part && part !== ".");
    const source = sources.join(" → ") || "下载目录";
    const item = node("li");
    item.append(node("strong", source), node("p", error.message));
    list.append(item);
  }
  const disclosure = MaterialUI.errorDetails(`处理错误（${errors.length} 项）`, "");
  disclosure.lastElementChild.replaceChildren(list);
  return disclosure;
}

function continueLink(manifest) {
  return link("继续此批次", "?" + new URLSearchParams({manifest}));
}

async function pollJob(id, view) {
  try {
    const job = await api("job/" + id);
    showJob(job, view);
    if (job.status === "running") setTimeout(() => pollJob(id, view), 450);
  } catch (error) {
    byId("backup-progress").hidden = true;
    message("job-status", error.message, true, "读取批次进度失败");
    byId("result").replaceChildren(button("重试读取进度", () => pollJob(id, view)));
    state.running = false;
    updateNavigation();
  }
}

function jobStorageAccess(action, value) {
  try {
    if (action === "read") return sessionStorage.getItem(jobStorage);
    if (action === "save") sessionStorage.setItem(jobStorage, value);
    else sessionStorage.removeItem(jobStorage);
  } catch (error) {
    message("storage-warning", "浏览器限制了本页的会话存储，刷新后可能无法自动找回任务进度。\n" + error.message,
      true, "任务进度记录不可用");
  }
}

async function startJob(request, view) {
  if (!request || state.running) return;
  state.running = true;
  updateNavigation();
  const page = state.page;
  jobStorageAccess("save", JSON.stringify({id: request.id, view}));
  try {
    const job = await api("start", request);
    showJob(job, view);
    if (job.status === "running") pollJob(job.id, view);
  } catch (error) {
    state.running = false;
    updateNavigation();
    jobStorageAccess("clear");
    if (page === "batch") batchError(error);
    else message("manifest-error", error.message, true);
  }
}

async function refreshHome() {
  state.home = await api("home");
  message("warning", state.home.settings.warning, true);
  message("recent-status", "");
  byId("load-error-panel").hidden = true;
  renderRecent(byId("overview-recent"), state.home.recent.slice(0, 5));
  renderRecent(byId("recent"), state.home.recent);
  updateNavigation();
}

async function loadHome() {
  const retry = byId("retry-home");
  if (retry.disabled) return false;
  retry.disabled = true;
  message("recent-status", "正在读取批次记录…");
  try {
    await refreshHome();
    return true;
  } catch (error) {
    message("recent-status", "");
    message("load-error", error.message, true);
    byId("load-error-panel").hidden = false;
    return false;
  } finally {
    retry.disabled = false;
  }
}

for (const control of pageControls) {
  control.disabled = true;
  control.addEventListener("click", () => {
    const page = control.dataset.page;
    if (page === state.page) return;
    if (page in titles) selectMode(page);
    else {
      show(page);
      if (page === "settings") {
        showSettings();
        message("settings-message", "");
      }
      if (page === "author" || page === "cache") openToolPage(page);
    }
  });
}
byId("manifest-field").append(pathField("manifest", "批次清单", "manifest", "manifest-error"));
byId("batch-paths").append(
  pathField("source", "下载目录", "directory", "batch-error"),
  pathField("staging", "暂存目录", "directory", "batch-error"),
  pathField("backup", "备份目录", "directory", "batch-error"),
);
byId("save-field").append(pathField("save", "ContainersRoot 目录", "directory", "batch-error"));
buildSettingsForm();
byId("manifest-form").addEventListener("submit", event => { event.preventDefault(); inspect(); });
byId("manifest").addEventListener("input", () => {
  inspectionRequest += 1;
  byId("manifest-form").querySelector("button[type='submit']").disabled = false;
  byId("inspection").hidden = true;
  message("inspection-status", "");
  message("manifest-error", "");
});
byId("batch-form").addEventListener("input", invalidatePreview);
byId("batch-form").addEventListener("submit", preview);
byId("detected-save").addEventListener("change", event => {
  selectDetectedSave(event);
  invalidatePreview();
});
byId("start").addEventListener("click", () => startJob(state.confirmation));
byId("settings-form").addEventListener("submit", event => { event.preventDefault(); saveSettings(); });
byId("reset-settings").addEventListener("click", () => saveSettings(true));
byId("reload-settings").addEventListener("click", async () => {
  try {
    await refreshHome();
    showSettings();
    message("settings-message", "设置已加载。");
  } catch (error) {
    message("settings-message", error.message, true);
  }
});
byId("home").addEventListener("click", () => {
  if (state.page === "landing") return;
  jobStorageAccess("clear");
  if (location.search) history.replaceState(null, "", location.pathname);
  show("landing");
  loadHome();
});

async function init() {
  if (!await loadHome()) return;
  const savedJob = jobStorageAccess("read");
  const manifest = new URLSearchParams(location.search).get("manifest");
  if (savedJob) {
    let saved;
    try {
      saved = JSON.parse(savedJob);
      if (!saved?.id || typeof saved.id !== "string") throw new Error("缺少任务编号。");
    } catch (error) {
      jobStorageAccess("clear");
      message("storage-warning", "上次保存的任务记录无效。\n" + error.message, true, "无法恢复任务进度");
      return;
    }
    const {id, view} = saved;
    state.running = true;
    show("job");
    pollJob(id, view);
  } else if (manifest) {
    show("continue");
    byId("manifest").value = manifest;
    inspect();
  }
}

byId("retry-home").addEventListener("click", () => state.home ? loadHome() : init());
updateNavigation();
init();
