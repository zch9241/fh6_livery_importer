"use strict";

const labels = {
  retained: "保留",
  review: "待审核",
  pending_import: "待导入",
  blocked_save: "存档冲突",
  blocked_batch: "批内冲突",
  invalid_stage: "暂存文件异常",
  skipped: "不导入",
  removed: "已从本批删除",
  imported: "已导入存档",
  reverted: "已撤销新增",
  unavailable_save: "存档目录不可用",
};
const phases = {batch: "同批审核", save: "存档审核", metadata: "元数据预览", import: "导入与恢复"};
const filters = [
  ["all", "全部", () => true, "查看本批所有审核记录，包括已决定不导入和已删除暂存副本的涂装。"],
  ["review", "待核对", item => Boolean(item.old_version_error)
    || ["review", "blocked_save", "blocked_batch", "invalid_stage", "unavailable_save"].includes(item.status),
    "查看需要做决定的同车对照、目录冲突和暂存文件异常。"],
  ["pending_import", "待导入", item => item.status === "pending_import", "查看已排入本批待导入清单的涂装。"],
];
const state = {report: null, id: null, filter: "review", busy: false, comparison: null, selection: [], locationNotice: null};
let locationsLoading = false;
const collator = new Intl.Collator("zh-CN", {numeric: true, sensitivity: "base"});
const percent = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 2});
const workspace = document.querySelector("#workspace");
const notice = document.querySelector("#notice");
const refresh = document.querySelector("#refresh");
const backToBatch = document.querySelector("#back-to-batch");
const backToSave = document.querySelector("#back-to-save");
const openMetadata = document.querySelector("#open-metadata");
const backToMetadata = document.querySelector("#back-to-metadata");
const openImport = document.querySelector("#open-import");
const review = document.querySelector("#review");
const saveNavigation = document.querySelector("#save-navigation");
const progressSteps = review.querySelectorAll(".review-progress li");
const batchDialog = document.querySelector("#batch-comparison");
const authorDialog = document.querySelector("#author-dialog");
const authorFailuresDialog = document.querySelector("#author-failures-dialog");
const importDialog = document.querySelector("#import-dialog");
const deleteDialog = document.querySelector("#delete-dialog");
const restoreDialog = document.querySelector("#restore-dialog");
const fileChangesDialog = document.querySelector("#file-changes-dialog");
const hoverPreview = document.querySelector("#hover-preview");
const fullPreview = document.querySelector("#full-preview");
const fullImage = fullPreview.querySelector("img");
let hoverTimer;
const {withHelp, errorDetails} = MaterialUI;

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(label, click, className, disabled = false) {
  const style = className === "danger" ? "border text-danger" : className || "border";
  const element = node("button", label, style);
  element.type = "button";
  element.disabled = disabled;
  element.addEventListener("click", click);
  return element;
}

function sourceName(source) {
  return [source.source_archive, ...source.nested_archives, source.directory_path].filter(Boolean).join(" → ");
}

function sourcesFor(item) {
  const sources = item.sources.map(sourceName);
  if (!sources.length) return node("span", "来源无法读取", "subtle");
  const details = node("details", null, "sources");
  const summary = node("summary");
  const first = node("span", sources[0], "source-first");
  withHelp(summary, state.report.source_root + "\\" + sources[0]);
  summary.append(
    first, node("span", sources.length > 1 ? "展开 " + (sources.length - 1) + " 条" : "展开", "source-expand"),
    node("span", "收起", "source-collapse"),
  );
  details.append(summary);
  if (sources.length === 1) return details;
  const list = node("ul");
  for (const text of sources.slice(1)) {
    const entry = node("li", text);
    entry.title = state.report.source_root + "\\" + text;
    list.append(entry);
  }
  details.append(list);
  return details;
}

function hideHoverPreview() {
  clearTimeout(hoverTimer);
  hoverPreview.hidden = true;
}

function showHoverPreview(img) {
  if (!img.parentElement?.matches(":hover") || !img.naturalWidth || fullPreview.open) return;
  const rect = img.getBoundingClientRect();
  const gap = 12;
  const viewWidth = document.documentElement.clientWidth;
  const viewHeight = document.documentElement.clientHeight;
  const ratio = img.naturalWidth / img.naturalHeight;
  const width = Math.min(640, viewWidth - 2 * gap, viewHeight * .7 * ratio);
  const height = width / ratio;
  let left = rect.right + gap;
  let top = rect.top + (rect.height - height) / 2;
  if (left + width > viewWidth - gap) {
    left = rect.left - gap - width;
    if (left < gap) {
      left = rect.left + (rect.width - width) / 2;
      top = viewHeight - rect.bottom >= rect.top ? rect.bottom + gap : rect.top - gap - height;
    }
  }
  hoverPreview.style.width = width + "px";
  hoverPreview.style.left = Math.max(gap, Math.min(left, viewWidth - width - gap)) + "px";
  hoverPreview.style.top = Math.max(gap, Math.min(top, viewHeight - height - gap)) + "px";
  hoverPreview.src = img.currentSrc;
  hoverPreview.hidden = false;
}

function imageFor(card, {preview = false} = {}) {
  const reason = card.file_errors?.["bigThumb.webp"];
  if (reason) return errorDetails("缩略图读取失败", reason);
  if (!card.thumbnail) return node("div", "无缩略图", "image-placeholder");
  const img = node("img");
  img.alt = (card.name || card.target_name) + "的缩略图";
  img.decoding = "async";
  let element = img;
  if (preview) {
    img.classList.add("responsive");
    img.loading = "lazy";
    const trigger = button("", () => {
      hideHoverPreview();
      fullImage.alt = card.name || card.target_name;
      fullImage.src = img.currentSrc;
      fullImage.style.setProperty("--image-ratio", img.naturalWidth / img.naturalHeight);
      fullPreview.showModal();
    }, "thumbnail-button", true);
    trigger.setAttribute("aria-label", "查看全图：" + (card.name || card.target_name));
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.addEventListener("pointerenter", event => {
      if (event.pointerType !== "mouse") return;
      hideHoverPreview();
      hoverTimer = setTimeout(() => showHoverPreview(img), 300);
    });
    trigger.addEventListener("pointerleave", hideHoverPreview);
    img.addEventListener("load", () => { trigger.disabled = false; }, {once: true});
    trigger.append(img);
    element = trigger;
  }
  img.addEventListener("error", () => element.replaceWith(MaterialUI.thumbnailFailure(img.src, card.target_name + " / bigThumb.webp")));
  img.src = card.thumbnail;
  return element;
}

fullPreview.querySelector("button").addEventListener("click", () => fullPreview.close());
fullPreview.addEventListener("click", event => {
  if (event.target === fullPreview) fullPreview.close();
});
fullPreview.addEventListener("close", () => fullImage.removeAttribute("src"));
function hideMovedPreview() {
  if (!hoverPreview.hidden) hideHoverPreview();
}
window.addEventListener("scroll", hideMovedPreview, true);
window.addEventListener("resize", hideMovedPreview);
window.addEventListener("blur", hideHoverPreview);
document.addEventListener("keydown", event => {
  if (event.key === "Escape") hideHoverPreview();
});

function identityValue(identity) {
  return identity == null ? "无法读取" : node("code", identity, "identity-value");
}

function isBlankAuthor(name) {
  return name != null && !/[^\s\p{Cf}]/u.test(name);
}

function authorValue(name) {
  if (name == null) return "无法读取";
  return isBlankAuthor(name) ? node("strong", "空", "danger") : name;
}

function detailFields(entries) {
  const fields = node("dl");
  for (const [key, value] of entries) {
    const definition = node("dd");
    definition.append(value);
    fields.append(node("dt", key), definition);
  }
  return fields;
}

function pathDisclosure(id, label, path) {
  const details = node("details", null, "path-disclosure");
  details.id = id;
  details.open = Boolean(document.getElementById(id)?.open);
  details.append(node("summary", label), node("p", path, "subtle"));
  return details;
}

function showCard(card, title, source, controls = []) {
  const element = node("article", null, "card no-margin");
  const toolbar = node("div", null, "card-toolbar");
  toolbar.append(node("h3", title), ...controls);
  const body = node("div", null, "card-body");
  const fields = detailFields([
    ["作者显示名", authorValue(card.author)],
    ["header 身份字段", identityValue(card.header_author_identity)],
    ["C_livery 身份字段", identityValue(card.body_author_identity)],
    ["目录", card.target_name],
    ["来源", source],
  ]);
  body.append(node("h4", card.name || "无涂装名称"), fields);
  if (card.header_author_identity != null && card.body_author_identity != null
      && card.header_author_identity !== card.body_author_identity) {
    body.append(node("p", "header 与 C_livery 的作者身份字段不同。", "subtle danger"));
  }
  if (card.metadata_error) body.append(errorDetails("元数据读取失败", card.metadata_error));
  element.append(toolbar, imageFor(card), body);
  return element;
}

function vinylScore(score) {
  return score < 100 && score >= 99.995 ? ">99.99%" : percent.format(score / 100);
}

function nameAndVersion(name, sources = []) {
  const version = /(?:\bver(?:sion)?\.?\s*|v\s*|第\s*)(\d+(?:\.\d+)*)(?:\s*版)?(?![\d\w])/i;
  const text = name.normalize("NFKC");
  const detected = [text, ...sources.map(sourceName)].map(value => value.match(version)).find(Boolean);
  return {
    name: text.replace(version, "").toLocaleLowerCase().replace(/[\p{P}\p{Z}]/gu, ""),
    version: detected ? detected[1] : "",
  };
}

function sortComparisons(item, comparisons) {
  const target = nameAndVersion(item.card.name, item.sources);
  const name = comparison => nameAndVersion(comparison.card.name);
  const sameName = other => Number(Boolean(target.name) && other.name === target.name);
  comparisons.sort((left, right) => {
    const a = name(left);
    const b = name(right);
    return Number(right.directory_conflict) - Number(left.directory_conflict)
      || (right.vinyl_similarity?.score ?? -1) - (left.vinyl_similarity?.score ?? -1)
      || sameName(b) - sameName(a)
      || collator.compare(a.name, b.name)
      || collator.compare(b.version, a.version)
      || right.card.timestamp.localeCompare(left.card.timestamp)
      || left.card.target_name.localeCompare(right.card.target_name);
  });
}

function renderList() {
  const selector = document.querySelector("#filters");
  const nav = document.querySelector("#candidates");
  const scrollPosition = nav.scrollTop;
  selector.replaceChildren();
  for (const [key, label, includes, description] of filters) {
    const element = button(label + " " + state.report.candidates.filter(includes).length, () => {
      state.filter = key;
      nav.scrollTop = 0;
      if (!state.report.candidates.some(item => item.id === state.id && includes(item))) state.id = null;
      render();
    }, null, state.busy);
    element.setAttribute("aria-pressed", String(key === state.filter));
    selector.append(withHelp(element, description));
  }
  const includes = filters.find(([key]) => key === state.filter)[2];
  const items = state.report.candidates.filter(includes);
  if (!items.some(item => item.id === state.id)) {
    state.id = items[0]?.id ?? null;
    state.comparison = null;
  }
  nav.replaceChildren();
  for (const item of items) {
    const collision = item.save_conflict || item.batch_conflicts.length;
    const element = button(null, () => {
      state.id = item.id;
      state.comparison = null;
      render();
    }, "candidate border", state.busy);
    element.setAttribute("aria-current", String(item.id === state.id));
    element.append(node("strong", item.card?.name || item.target_name), node("span",
      item.id + " / 车型 " + item.carid + " / " + labels[item.status] + (collision ? " / 同名目录" : ""),
      collision ? "subtle danger" : "subtle"));
    nav.append(element);
  }
  if (!items.length) nav.append(node("p", "当前没有符合条件的涂装。", "empty"));
  nav.scrollTop = scrollPosition;
}

function deleteButton(item) {
  const trigger = button("删除暂存副本", () => showDeleteConfirmation(item), "danger", state.busy);
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}

function showDeleteConfirmation(item) {
  const title = node("h2", "删除暂存副本？");
  title.id = "delete-dialog-title";
  const name = item.card?.name || item.target_name || item.id;
  const description = node("p", `将从当前批次删除「${name}」的暂存副本。下载原件会保留。`);
  description.id = "delete-dialog-description";
  const actions = node("div", null, "dialog-actions");
  const cancel = button("取消", () => deleteDialog.close());
  cancel.autofocus = true;
  actions.append(cancel, button("删除暂存副本", () => {
    deleteDialog.close();
    requestReview({candidate_id: item.id, action: "remove"});
  }, "danger"));
  deleteDialog.replaceChildren(title, description, actions);
  deleteDialog.showModal();
}

function exclusionButton(item) {
  const excluded = item.status === "skipped";
  return withHelp(button(excluded ? "恢复" : "不导入", () => requestReview({
    candidate_id: item.id, action: excluded ? "reset" : "skip",
  }), null, state.busy), excluded ? "恢复此候选，重新检查当前审核条件。"
    : "将这份涂装排除在本批导入之外，保留暂存副本和下载原件。");
}

function comparisonDetails(comparison, candidate) {
  const detail = node("div", null, "diff");
  const vinyl = comparison.vinyl_similarity;
  const details = node("details", null, "comparison-details");
  details.append(node("summary", "详情"));
  if (vinyl) {
    const summary = node("p", "纹饰相似度 ");
    const score = vinylScore(vinyl.score);
    summary.append(vinyl.score === 100 ? node("strong", score, "full-score") : score);
    detail.append(summary);
    details.append(node("p", `左侧 ${vinyl.candidate_layers} 层，右侧 ${vinyl.comparison_layers} 层，匹配 ${vinyl.matching} 层`, "subtle"));
  } else {
    detail.append(node("p", "纹饰相似度无法计算", "subtle"));
    const errors = [candidate.vinyl_error, comparison.card.vinyl_error].filter(Boolean);
    for (const error of errors.length ? errors : ["两份涂装均无纹饰"]) {
      details.append(node("p", error, "subtle"));
    }
  }
  if (comparison.same_files.length) {
    details.append(node("p", "相同文件 " + comparison.same_files.join("、"), "subtle"));
  }
  if (comparison.unavailable_files.length) {
    details.append(node("p", "无法读取的文件 " + comparison.unavailable_files.join("、"), "subtle danger"));
  }
  detail.append(details);
  if (comparison.same_author) {
    detail.append(node("p", comparison.author_identity_differs ? "作者同名，身份字段不同" : "同一作者", "subtle"));
  }
  if (comparison.directory_conflict) detail.append(node("p", "两份涂装使用同一个目标目录。", "danger"));
  return detail;
}

function renderBatchDialog(candidates) {
  const [left, right] = state.selection.map(id => candidates.get(id));
  const comparison = left?.comparisons.find(other => other.candidate_id === right?.id);
  if (!comparison) {
    if (batchDialog.open) batchDialog.close();
    return;
  }
  const heading = node("div", null, "workspace-head");
  heading.append(node("h2", "同批涂装对照"), button("关闭", () => batchDialog.close()));
  const pair = node("div", null, "compare-grid");
  for (const item of [left, right]) {
    pair.append(showCard(item.card, "候选 " + item.id, sourcesFor(item), [exclusionButton(item), deleteButton(item)]));
  }
  batchDialog.replaceChildren(heading, pair, comparisonDetails(comparison, left.card));
  if (!batchDialog.open) batchDialog.showModal();
}

function galleryCard(item, candidates) {
  const card = node("article", null, "card gallery-card ui-panel no-margin");
  const body = node("div", null, "card-body");
  const head = node("div", null, "gallery-card-head");
  const directory = item.card?.target_name || item.target_name;
  const name = item.card?.name || directory;
  const status = node("span", labels[item.status], "ui-badge");
  if (item.batch_conflicts.length || item.reason) status.dataset.tone = "warning";
  head.append(node("h4", name), status);
  body.append(head);
  const inactive = ["removed", "imported", "reverted"].includes(item.status);
  const model = item.car_name || `车辆 ID ${formatCarid(item.carid)}`;
  const author = item.card && !["imported", "reverted"].includes(item.status) ? authorValue(item.card.author) : "—";
  const fields = detailFields([["车型", model], ["作者", author]]);
  fields.className = "gallery-card-fields no-margin";
  body.append(fields);
  const technical = node("details", null, "path-disclosure");
  const technicalFields = [
    ["涂装名称", name], ["车型", model], ["作者", typeof author === "string" ? author : author.cloneNode(true)],
    ["目录", directory],
  ];
  if (item.car_name) technicalFields.push(["车辆 ID", formatCarid(item.carid)]);
  if (item.card && !inactive) {
    technicalFields.push(["header 身份字段", identityValue(item.card.header_author_identity)],
      ["C_livery 身份字段", identityValue(item.card.body_author_identity)]);
  }
  technical.append(node("summary", "技术详情"), detailFields(technicalFields));
  body.append(technical);
  body.append(sourcesFor(item));
  if (item.reason) body.append(errorDetails(labels[item.status], item.reason));
  if (!inactive) {
    const actions = node("div", null, "actions gallery-actions");
    const first = candidates.get(state.selection[0]);
    const compare = button("对照", () => {
      state.selection = state.selection.includes(item.id)
        ? state.selection.filter(id => id !== item.id) : [...state.selection.slice(-1), item.id];
      renderBatch(item.id);
    }, null, state.busy || !item.comparisons.length || Boolean(first && first.carid !== item.carid));
    compare.dataset.compareCandidate = item.id;
    compare.setAttribute("aria-pressed", String(state.selection.includes(item.id)));
    actions.append(withHelp(compare, "选择同一车型的两张卡片，进行详细比较。"),
      exclusionButton(item), deleteButton(item));
    body.append(actions);
  }
  const media = node("div", null, "gallery-media");
  media.append(item.card && !inactive
    ? imageFor(item.card, {preview: true}) : node("div", "无缩略图", "image-placeholder"));
  card.append(media, body);
  return card;
}

function galleryGrid(ids, candidates) {
  const grid = node("div", null, "gallery-grid");
  for (const id of ids) grid.append(galleryCard(candidates.get(id), candidates));
  return grid;
}

function renderBatch(focusCandidate) {
  hideHoverPreview();
  const {candidates: items, batch_conflicts: conflicts, batch_groups: sections} = state.report;
  const candidates = new Map(items.map(item => [item.id, item]));
  state.selection = state.selection.filter(id => candidates.get(id)?.comparisons.length);
  workspace.replaceChildren();
  const heading = node("div", null, "workspace-head batch-heading");
  const title = node("div");
  const stats = node("div", null, "batch-stats");
  const conflictStatus = node("span", `同名冲突 ${conflicts.length} 组`, "ui-badge");
  if (conflicts.length) conflictStatus.dataset.tone = "warning";
  stats.append(node("span", `保留 ${items.filter(item => item.status === "retained").length} 份`, "ui-badge"), conflictStatus);
  title.append(node("h2", "同批审核"), stats);
  const actions = node("div", null, "actions batch-actions");
  if (state.selection.length === 1) {
    actions.append(node("p", "已选候选 " + state.selection[0] + "，请选择另一份同车涂装。", "subtle"),
      button("取消选择", () => { state.selection = []; renderBatch(); }, null, state.busy));
  }
  actions.append(button("进入存档审核", () => requestReview({action: "complete_batch"}),
    "primary ui-action", state.busy || conflicts.length > 0));
  heading.append(title, actions);
  workspace.append(heading);

  if (!items.length) workspace.append(node("p", "本批没有候选涂装", "empty"));
  const otherIds = [];
  for (const section of sections) {
    otherIds.push(...section.other);
    const groups = [
      ...section.conflicts.map(ids => [
        ids.some(id => candidates.get(id).batch_conflicts.length) ? "同名冲突（最多保留一份）" : "同名目录",
        ids,
      ]),
      ...section.similar.map(ids => ["相似度 ≥ " + state.report.similarity_threshold + "%", ids]),
    ];
    if (!groups.length) continue;
    const area = node("section", null, "gallery-section");
    const carName = candidates.get(groups[0][1][0]).car_name;
    area.append(node("h3", carName || "车型 " + section.carid));
    for (const [label, ids] of groups) {
      const group = node("div", null, "gallery-group");
      group.append(node("p", label, "subtle"), galleryGrid(ids, candidates));
      area.append(group);
    }
    workspace.append(area);
  }
  if (otherIds.length) {
    const area = node("section", null, "gallery-section");
    area.append(node("h3", "其他候选"), galleryGrid(otherIds, candidates));
    workspace.append(area);
  }
  renderBatchDialog(candidates);
  if (focusCandidate && !batchDialog.open) {
    workspace.querySelector(`[data-compare-candidate="${CSS.escape(focusCandidate)}"]`)?.focus();
  }
}

function renderSaveComparison(item, controls) {
  const comparisons = [...item.comparisons];
  const pair = node("div", null, "compare-grid");
  pair.append(showCard(item.card, "新涂装", sourcesFor(item), [deleteButton(item)]));
  workspace.append(pair);
  if (!comparisons.length) {
    pair.append(node("p", "当前没有存档对照。", "empty"));
    return;
  }
  sortComparisons(item, comparisons);
  const picker = node("select");
  picker.setAttribute("aria-label", "存档对照");
  for (const other of comparisons) {
    const score = other.vinyl_similarity ? vinylScore(other.vinyl_similarity.score) : "无纹饰评分";
    const name = other.card.name || other.card.target_name;
    const option = node("option", (other.directory_conflict ? "同名冲突　" : "") + `${name} · ${score}`);
    if (other.vinyl_similarity?.score === 100) option.className = "full-score";
    option.value = other.card.target_name;
    picker.append(option);
  }
  const preferred = comparisons.find(other => other.card.target_name === state.comparison)
    ?? comparisons.find(other => other.card.target_name === controls.oldDirectory);
  if (preferred) picker.value = preferred.card.target_name;

  const details = node("div");
  workspace.append(details);
  const sourceControl = node("div", null, "compare-picker");
  const pickerField = node("div", null, "field border small no-margin");
  pickerField.append(picker);
  sourceControl.append(node("span", comparisons.length + " 份对照", "subtle"), pickerField);
  function showSelected() {
    const selected = comparisons.find(other => other.card.target_name === picker.value);
    const name = selected.card.target_name;
    const mark = button("标记为待删除", () => {
      controls.oldDirectory = controls.oldDirectory === name ? null : name;
      controls.oldSha256 = controls.oldDirectory ? selected.card.sha256 : null;
      mark.setAttribute("aria-pressed", String(controls.oldDirectory === name));
      controls.summary.textContent = controls.oldDirectory ? "待删除 " + controls.oldDirectory : "";
      controls.approve.disabled = controls.blocked || (controls.requiresOldChoice && !controls.oldDirectory);
    }, null, controls.blocked || Boolean(selected.card.unavailable_files.length));
    mark.setAttribute("aria-pressed", String(controls.oldDirectory === name));
    const savedCard = showCard(selected.card, "已有涂装", state.report.save_path + "\\" + name, [
      sourceControl, withHelp(mark, "标记或取消标记这份存档涂装，方便进游戏后手动删除（仅在选择“加入待导入”功能时有效）"),
    ]);
    if (pair.children.length === 2) pair.lastElementChild.replaceWith(savedCard);
    else pair.append(savedCard);
    details.replaceChildren(comparisonDetails(selected, item.card));
  }
  picker.addEventListener("change", () => {
    state.comparison = picker.value;
    showSelected();
    picker.focus();
  });
  showSelected();
}

function renderWorkspace() {
  const item = state.report.candidates.find(candidate => candidate.id === state.id);
  workspace.replaceChildren();
  if (!item) {
    workspace.append(node("p", "当前没有符合条件的候选。", "empty"));
    return;
  }
  const heading = node("div", null, "workspace-head");
  const identity = node("div");
  identity.append(node("h2", item.target_name),
    node("p", labels[item.status] + " / 车型 " + item.carid),
    node("p", "候选 " + item.id, "subtle"));
  heading.append(identity);
  workspace.append(heading);

  if (item.reason) workspace.append(errorDetails(labels[item.status], item.reason));
  if (["imported", "reverted", "unavailable_save"].includes(item.status)) {
    if (item.card.name) workspace.append(node("h3", item.card.name));
    workspace.append(sourcesFor(item));
    return;
  }
  if (item.status === "removed") {
    workspace.append(showCard(item.card, labels.removed, sourcesFor(item)));
    return;
  }
  if (item.save_conflict) {
    workspace.append(errorDetails("存档目标目录冲突", "存档存在同名目标目录，无法加入待导入清单。 " + item.save_conflict));
  }
  if (item.batch_conflicts.length) {
    workspace.append(errorDetails("批次目标目录冲突", "本批候选 " + item.batch_conflicts.join("、")
      + " 使用同名目录，请返回同批审核处理。"));
  }
  if (item.status === "invalid_stage" && !item.reason) {
    workspace.append(node("p", "暂存文件缺失或已变化，无法加入待导入清单。", "alert"));
  }
  const decision = state.report.decisions[item.id];
  const requiresOldChoice = Boolean(item.old_version_error);
  const oldDirectory = requiresOldChoice ? null : decision?.old_directory;
  const controls = {
    oldDirectory, oldSha256: oldDirectory ? decision.old_sha256 : null, requiresOldChoice,
    summary: node("p", oldDirectory ? "待删除 " + oldDirectory : "", "subtle"),
    blocked: state.busy || Boolean(item.save_conflict || item.batch_conflicts.length)
      || item.status === "invalid_stage" || item.status === "skipped",
  };
  if (requiresOldChoice) workspace.append(errorDetails("旧版涂装校验失败", item.old_version_error));
  controls.approve = button("加入待导入", () => requestReview({
    candidate_id: item.id, action: "approve", old_directory: controls.oldDirectory ?? null,
    old_sha256: controls.oldSha256,
  }), "primary", controls.blocked || requiresOldChoice);
  const actions = node("div", null, "actions");
  actions.append(
    withHelp(controls.approve,
    "将当前候选加入待导入清单，并保存选中的待删除标记。"),
    exclusionButton(item),
  );
  if (item.action && item.status !== "skipped") {
    actions.append(withHelp(button(requiresOldChoice ? "清除待删除标记" : "重置",
      () => requestReview({candidate_id: item.id, action: "reset"}),
      null, state.busy), "清除当前候选的审核决定和待删除标记，再按现在的存档对照重新判定。"));
  }
  workspace.append(actions, controls.summary);
  if (item.card) renderSaveComparison(item, controls);
  else workspace.append(deleteButton(item), sourcesFor(item));
}

function formatCarid(carid) {
  return carid == null ? "未读取到" : String(carid).padStart(4, "0");
}

function authorSnapshot(title, author) {
  const section = node("section", null, "author-snapshot");
  section.append(node("h4", title), detailFields([
    ["作者", authorValue(author.name)],
    ["header 身份字段", identityValue(author.identity)],
    ["C_livery 身份字段", identityValue(author.body_identity)],
  ]));
  return section;
}

function showAuthorDialog(item, restore = false) {
  const header = node("div", null, "comparison-head");
  const heading = node("h2", restore ? "恢复原始作者" : item ? "选择作者身份" : "存档作者");
  heading.id = "author-dialog-title";
  header.append(heading, button(item ? "取消" : "关闭", () => authorDialog.close()));
  authorDialog.replaceChildren(header);
  if (item) authorDialog.append(node("p", item.target_name, "subtle"));

  if (!item) {
    authorDialog.append(...MaterialUI.authorTable(state.report.metadata.authors));
    authorDialog.showModal();
    return;
  }

  const current = {
    name: item.card.author, identity: item.card.header_author_identity, body_identity: item.card.body_author_identity,
  };
  const diff = node("div", null, "author-diff");
  let selected = restore ? item.author_edit.before : null;
  const confirm = button(restore ? "确认恢复原始作者" : "确认修改作者", () => {
    if (!selected) return;
    let authorFields = {};
    if (!restore) {
      authorFields = selected.manual ? {manual_identity: selected.identity}
        : {author_name: selected.name, author_identity: selected.identity};
    }
    authorDialog.close();
    requestReview({
      action: restore ? "restore_author" : "edit_author",
      candidate_id: item.id, header_sha256: item.card.sha256.header,
      body_sha256: item.card.sha256.C_livery, confirmed: true,
      ...authorFields,
    });
  }, "primary", !restore);
  const showDifference = () => {
    diff.replaceChildren(authorSnapshot("修改前", current));
    if (selected) diff.append(authorSnapshot("修改后", selected));
    confirm.disabled = !selected || (current.name === selected.name && current.identity === selected.identity
      && current.body_identity === selected.body_identity);
  };
  if (!restore) {
    const label = node("label", "手动输入身份字段");
    const field = node("div", null, "field border small author-search-field");
    const input = node("input");
    input.id = label.htmlFor = "manual-author-identity";
    input.placeholder = "16 位十六进制值，沿用当前作者名";
    input.autocomplete = "off";
    input.spellcheck = false;
    const error = node("p", null, "subtle danger");
    error.id = "manual-author-identity-error";
    error.setAttribute("aria-live", "polite");
    input.setAttribute("aria-describedby", error.id);
    input.addEventListener("input", () => {
      const checked = authorDialog.querySelector(".author-table input:checked");
      if (checked) checked.checked = false;
      const value = input.value.trim();
      const valid = /^[0-9a-fA-F]{16}$/.test(value);
      const identity = value.toUpperCase();
      selected = valid ? {name: current.name, identity, body_identity: identity, manual: true} : null;
      const invalid = Boolean(value) && !valid;
      input.setAttribute("aria-invalid", String(invalid));
      error.textContent = invalid ? "请输入恰好 16 位字符，仅限 0–9、A–F。" : "";
      showDifference();
    });
    const authors = state.report.metadata.authors;
    if (authors.length) {
      authorDialog.append(...MaterialUI.authorTable(authors, author => {
        input.value = "";
        input.removeAttribute("aria-invalid");
        error.textContent = "";
        selected = author ? {...author, body_identity: author.identity} : null;
        showDifference();
      }));
    }
    field.append(input);
    authorDialog.append(label, field, error);
  }
  showDifference();
  authorDialog.append(diff, confirm);
  authorDialog.showModal();
}

function showAuthorFailures(failures) {
  const heading = node("h2", "存档作者读取失败");
  heading.id = "author-failures-title";
  const close = button("关闭", () => authorFailuresDialog.close());
  close.autofocus = true;
  const header = node("div", null, "comparison-head");
  header.append(heading, close);
  const scroll = node("div", null, "dialog-table-scroll");
  scroll.tabIndex = 0;
  const table = node("table", null, "dialog-table failure-table");
  const columns = table.createTHead().insertRow();
  for (const label of ["存档路径", "失败原因"]) {
    const column = node("th", label);
    column.scope = "col";
    columns.append(column);
  }
  const rows = table.createTBody();
  for (const {path, reason} of failures) {
    const row = rows.insertRow();
    row.insertCell().textContent = path;
    row.insertCell().textContent = reason;
  }
  scroll.append(table);
  authorFailuresDialog.replaceChildren(header, scroll);
  authorFailuresDialog.showModal();
}

function authorCheckResult(card, preview) {
  if (card.author == null) return "作者名无法读取";
  if (isBlankAuthor(card.author)) return "作者为空";
  if (!preview.author_in_save) return "存档未收录该作者";
  if (card.header_author_identity == null) return "header 身份字段无法读取";
  return preview.author_identity_differs ? "存档中同名作者的身份字段不同" : "与存档中的作者身份一致";
}

function renderMetadata() {
  const {items, authors, scan_failures: failures = []} = state.report.metadata;
  const candidates = new Map(state.report.candidates.map(item => [item.id, item]));
  const heading = node("div", null, "workspace-head");
  const actions = node("div", null, "header-actions");
  actions.append(button("查看存档作者（" + authors.length + "）", () => showAuthorDialog(), null, state.busy));
  if (failures.length) {
    actions.append(withHelp(button("读取失败（" + failures.length + "）",
      () => showAuthorFailures(failures), "danger", state.busy), "查看失败的存档路径和原因。"));
  }
  heading.append(node("h2", "待导入涂装（" + items.length + "）"), actions);
  workspace.replaceChildren(heading);
  if (!items.length) {
    workspace.append(node("p", "待导入清单为空。", "empty"));
    return;
  }
  const grid = node("div", null, "gallery-grid metadata-grid");
  for (const preview of items) {
    const item = candidates.get(preview.id);
    const {card, author_edit: edit} = item;
    const entry = node("article", null, "card no-margin");
    const body = node("div", null, "card-body");
    body.append(node("h3", card.name || "无涂装名称"), detailFields([
      ["来源", sourcesFor(item)],
      ["目录", item.target_name],
      ["车型", preview.car_name || "未找到车型名称"],
      ["目录 carid", formatCarid(preview.directory_carid)],
      ["header carid", formatCarid(preview.header_carid)],
      ["当前作者", authorValue(card.author)],
      ["header 身份字段", identityValue(card.header_author_identity)],
      ["C_livery 身份字段", identityValue(card.body_author_identity)],
      ["作者信息", edit ? "已编辑作者信息" : "使用原始作者信息"],
      ["核对结果", authorCheckResult(card, preview)],
    ]));
    const warnings = [];
    if (card.metadata_error) warnings.push(card.metadata_error);
    if (preview.header_carid == null && !card.metadata_error) warnings.push("header 未包含车型编号。");
    if (preview.header_carid != null && Number(preview.directory_carid) !== preview.header_carid) {
      warnings.push("目录与 header 的 carid 不一致。");
    }
    if (card.body_author_identity == null && card.vinyl_error) warnings.push(card.vinyl_error);
    if (card.header_author_identity != null && card.body_author_identity != null
        && card.header_author_identity !== card.body_author_identity) {
      warnings.push("header 与 C_livery 的作者身份字段不同。");
    }
    if (warnings.length) body.append(errorDetails("元数据核对提醒", warnings.join("\n")));
    if (edit) {
      const details = node("details", null, "author-edit-details");
      const diff = node("div", null, "author-diff");
      diff.append(authorSnapshot("修改前", edit.before), authorSnapshot("修改后", edit.after));
      details.append(node("summary", "修改详情"), diff);
      body.append(details);
    }
    const actions = node("div", null, "actions gallery-actions");
    actions.append(withHelp(button("编辑作者", () => showAuthorDialog(item), null,
      state.busy || Boolean(card.metadata_error) || card.body_author_identity == null),
    "选择存档作者或手动输入身份字段，核对修改前后再确认。"));
    if (edit) actions.append(withHelp(button("恢复原始作者", () => showAuthorDialog(item, true), null, state.busy),
      "将暂存涂装的作者名和身份字段还原为下载时的值。"));
    body.append(actions);
    entry.append(imageFor(card, {preview: true}), body);
    grid.append(entry);
  }
  workspace.append(grid);
}

function renderGameLocations(locations) {
  const section = node("section", null, "game-locations");
  const heading = node("h2", "游戏内位置");
  heading.id = "game-locations-title";
  section.setAttribute("aria-labelledby", heading.id);
  section.append(heading);
  const controls = node("div", null, "actions");
  controls.append(withHelp(button("刷新位置", () => refreshLocations(true), null, state.busy || locationsLoading),
    "检测存档改动并重新计算当前涂装的行列。"));
  if (state.locationSession) {
    controls.append(withHelp(button("结束定位并标记", () => requestReview({action: "locate", method: "complete",
      session: state.locationSession}), null, state.busy), "也可在游戏内按 F3，仅结束当前目标的定位。"));
  }
  section.append(controls);
  if (locations.error) {
    section.append(errorDetails("游戏内位置计算失败", locations.error));
    return section;
  }

  section.append(node("p", locations.game_running
    ? "在游戏的「我的设计」首页把指针移到第 1 列上排，再点击目标卡片的「定位」。"
    : "请先启动 FH6 并进入「我的设计」首页，再点击目标卡片的「定位」。", "subtle"));
  if (locations.simulated_navigation) {
    section.append(node("p", `模拟按键每键按住 ${locations.key_hold_ms} 毫秒，键间隔 ${locations.key_gap_ms} 毫秒。`, "subtle"));
  } else {
    section.append(node("p", "游戏内快捷键 · F1 确认已到末列 · F2 重新定位 · F3 完成定位", "subtle"));
  }
  if (locations.old_versions.some(item => item.position)) {
    section.append(node("p", "可在游戏中手动删除旧版。删除后把指针移回第 1 列上排，并确认位置已更新。", "subtle"));
  }
  const status = node("div", null, "location-status");
  if (state.locationNotice?.error) status.append(errorDetails("自动定位失败", state.locationNotice.text));
  else status.textContent = state.locationNotice?.text || "";
  status.id = "location-status";
  status.setAttribute("role", "status");
  section.append(status);
  if (!locations.simulated_navigation && !locations.calibration_ready && state.report.navigator_url) {
    const link = node("a", "首次使用请先校准滚轮", "button border");
    link.href = state.report.navigator_url + "#calibration";
    section.append(link);
  }
  for (const [kind, title] of [["imported", "已导入"], ["old_versions", "待手动删除的旧版"]]) {
    const entries = locations[kind];
    if (!entries.length) continue;
    const group = node("div", null, "gallery-group");
    group.append(node("h3", `${title}（${entries.length}）`));
    const grid = node("div", null, "gallery-grid");
    for (const item of entries) {
      const card = node("article", null, "card no-margin location-card");
      const preview = node("div", null, "location-preview");
      const title = node("h4", item.name || "无涂装名称", "location-title");
      title.dataset.tooltip = title.textContent;
      const author = node("p", item.author?.trim() || "作者未知", "location-author");
      const date = item.game_date
        ? node("time", item.game_date.replaceAll("-", "/"), "location-date")
        : node("p", "日期未知", "location-date subtle");
      if (item.game_date) date.dateTime = item.game_date;
      preview.append(title, author, imageFor(item, {preview: true}), date);
      const body = node("div", null, "card-body");
      const {position} = item;
      const label = position
        ? `${position.row} 行 ${position.column} 列，共 ${locations.total_columns} 列`
        : "当前位置不可用";
      const fields = [
        ["车型", item.car_name || "未找到车型名称"],
        ["目录", item.target_name],
        ["位置", label],
      ];
      const completed = locations.completed?.[item.completion_key];
      if (position && !item.error && locations.simulated_navigation) {
        const keys = item.key_path.map(([key, count]) => `${key}×${count}`).join(" ");
        fields.push(["最短按键路线", keys || "就在起点，无需按键"]);
      }
      body.append(detailFields(fields));
      if (position && !item.error) {
        const method = locations.simulated_navigation ? "keys" : "wheel";
        const locate = () => requestReview({action: "locate", method, kind, candidate_id: item.candidate_id,
          target_name: item.target_name, ...position, total_columns: locations.total_columns});
        const actions = node("div", null, "actions gallery-actions");
        actions.append(withHelp(button("定位", locate, completed ? "tonal" : "primary", state.busy),
          locations.simulated_navigation ? "从「我的设计」首页开始，程序会发送方向键移动到目标涂装。"
            : "从「我的设计」首页开始，切回游戏后按右上角浮窗操作。"));
        body.append(actions);
      }
      if (item.file_changes?.length) {
        const labels = {modified: "已修改", missing: "缺失", unreadable: "无法读取"};
        const files = item.file_changes.map(file => `${file.path}（${labels[file.change]}）`).join("、");
        body.append(node("p", `存档文件变更：${files}`, "subtle"));
      }
      if (item.error) body.append(errorDetails(position ? "需要核对涂装身份" : "无法确定当前位置", item.error));
      if (item.metadata_error) body.append(errorDetails("涂装元数据读取失败", item.metadata_error));
      card.append(preview, body);
      grid.append(card);
    }
    group.append(grid);
    section.append(group);
  }
  return section;
}

async function refreshLocations(manual = false) {
  const report = state.report;
  const locations = report?.game_locations;
  if (!locations || locationsLoading || state.busy || !document.querySelector(".game-locations")) return;
  locationsLoading = true;
  try {
    const suffix = !manual && locations.revision ? "?revision=" + encodeURIComponent(locations.revision) : "";
    const next = await MaterialUI.readJSON(await MaterialUI.request("api/locations" + suffix, {cache: "no-store"}));
    if (state.report !== report || state.busy) return;
    const completed = next.completed || locations.completed;
    const justFinished = state.locationSession && Object.values(completed || {}).includes(state.locationSession);
    if (justFinished) state.locationSession = null;
    if (next.unchanged) {
      const fields = ["game_running", "calibration_ready", "simulated_navigation", "key_hold_ms", "key_gap_ms"];
      if (!justFinished && fields.every(field => next[field] === locations[field])
          && JSON.stringify(completed) === JSON.stringify(locations.completed)) return;
      for (const field of fields) locations[field] = next[field];
      locations.completed = completed;
    } else if (next.error) {
      if (next.error === locations.error && !manual) return;
      report.game_locations = next;
    } else {
      report.game_locations = next;
      if (locations.revision !== next.revision) {
        state.locationNotice = {text: locations.order_revision === next.order_revision
          ? "存档文件有改动，涂装顺序未变。"
          : "存档有改动，位置已更新。请从首页重新定位。"};
      } else if (manual) {
        state.locationNotice = {text: "已刷新游戏内位置。"};
      }
    }
    if (justFinished) state.locationNotice = null;
  } catch (error) {
    if (!manual || state.report !== report) return;
    state.locationNotice = {error: true, text: error.message};
  } finally {
    locationsLoading = false;
  }
  document.querySelector(".game-locations")?.replaceWith(renderGameLocations(report.game_locations));
}

const changeLabels = {added: "新增", removed: "移除", modified: "修改"};

function showFileChanges(title, target, changes, labels = changeLabels, emptyMessage = "没有文件变更。") {
  const heading = node("h2", title);
  heading.id = "file-changes-title";
  const header = node("div", null, "comparison-head");
  const close = button("关闭", () => fileChangesDialog.close());
  close.autofocus = true;
  header.append(heading, close);
  fileChangesDialog.replaceChildren(header, detailFields([["存档位置", target]]),
    node("p", changes.length ? `共 ${changes.length} 项` : emptyMessage));
  if (changes.length) {
    const list = node("ul", null, "restore-changes");
    for (const {path, change} of changes) list.append(node("li", labels[change] + " / " + path));
    fileChangesDialog.append(list);
  }
  fileChangesDialog.showModal();
}

function changesButton(title, target, changes, labels) {
  const trigger = button(`${title}（${changes.length} 项）`, () => showFileChanges(title, target, changes, labels));
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}

function showImportConfirmation(queue, saveRoot, token) {
  const heading = node("h2", "确认写入存档");
  heading.id = "import-dialog-title";
  const description = node("p", `将 ${queue.length} 份涂装写入以下存档。`);
  description.id = "import-dialog-description";
  const actions = node("div", null, "dialog-actions");
  const cancel = button("取消", () => importDialog.close());
  cancel.autofocus = true;
  actions.append(cancel, button("确认写入", () => {
    importDialog.close();
    requestReview({action: "commit_import", confirmed: true, plan_token: token});
  }, "primary"));
  const changes = queue.flatMap(item => Object.keys(item.sha256).sort().map(name =>
    ({path: item.target_name + "/" + name, change: "added"})));
  importDialog.replaceChildren(heading, description, detailFields([["目标存档", saveRoot]]),
    changesButton("查看将写入的文件", saveRoot, changes), actions);
  importDialog.showModal();
}

function renderImport() {
  const {pending_import: queue, candidates, save_root} = state.report;
  const {entries, backup_manifest: manifest, backup_exists: backedUp, legacy_backup: legacyBackup,
    account_root: account, blocked, plan_token: token, restore} = state.report.import;
  const committed = entries.filter(entry => entry.status === "committed");
  const heading = node("div", null, "workspace-head");
  heading.append(node("h2", `待导入 ${queue.length} 份，已导入 ${committed.length} 份`));
  if (queue.length) {
    heading.append(withHelp(button("确认写入存档", () => showImportConfirmation(queue, save_root, token),
      "primary", state.busy || Boolean(blocked)), "核对写入位置后导入待导入清单中的涂装。"));
  }
  const backupStatus = manifest || "首次写入前将为这份已有批次生成全量备份。";
  const backupLabel = legacyBackup ? "首次全量备份" : "本批全量备份";
  const backupRow = node("div", null, "backup-row");
  const backupHeading = node("div", null, "backup-heading");
  const backupPath = node("p", backupStatus, "subtle");
  backupPath.id = "batch-backup-path";
  backupPath.hidden = document.getElementById(backupPath.id)?.hidden ?? true;
  const toggleBackup = button(backupLabel, () => {
    backupPath.hidden = !backupPath.hidden;
    toggleBackup.setAttribute("aria-expanded", String(!backupPath.hidden));
  }, "backup-toggle");
  toggleBackup.setAttribute("aria-controls", backupPath.id);
  toggleBackup.setAttribute("aria-expanded", String(!backupPath.hidden));
  backupHeading.append(toggleBackup);
  if (!restore.pending && backedUp) {
    backupHeading.append(withHelp(button("查看存档与备份的差异", () =>
      requestReview({action: "preview_restore", restore_kind: "compare"}), null, state.busy),
    "只读比较当前存档和备份，写入暂停时也可使用。"));
    backupHeading.append(withHelp(button("恢复" + backupLabel,
      () => previewRestore("full"), null, state.busy || Boolean(restore.blocked)),
    "预览将替换的存档目录和文件变更。"));
  }
  backupRow.append(backupHeading, backupPath);
  const lastRestore = restore.last && pathDisclosure("last-restore-path", "最近一次恢复移出的原目录", restore.last.archive);
  workspace.replaceChildren(heading, detailFields([["账号目录", account]]));
  if (queue.length) workspace.append(node("p", "导入前请关闭 FH6，导入完成后再启动游戏。", "subtle"));
  if (blocked) workspace.append(errorDetails("写入暂停", blocked));
  workspace.append(backupRow);
  if (restore.blocked && restore.blocked !== blocked) workspace.append(errorDetails("恢复操作暂停", restore.blocked));
  if (restore.pending) {
    const recoveryActions = node("div", null, "actions");
    recoveryActions.id = "restore-actions";

    const disabled = state.busy || Boolean(restore.blocked);
    recoveryActions.append(
      button("继续恢复", () => requestReview({action: "resume_restore", confirmed: true}), "primary", disabled),
      button("撤回未完成的恢复", () => {
        if (window.confirm("撤回未完成的恢复并保留恢复前的存档？")) {
          requestReview({action: "cancel_restore", confirmed: true});
        }
      }, null, disabled),
    );
    workspace.append(recoveryActions);
  } else {
    backupRow.id = "restore-actions";
  }
  if (lastRestore) workspace.append(lastRestore);
  if (restore.last?.changes) workspace.append(changesButton("查看最近一次恢复的文件变更",
    restore.last.target, restore.last.changes));
  if (state.report.game_locations) workspace.append(renderGameLocations(state.report.game_locations));
  if (!queue.length && !entries.length) workspace.append(node("p", "待导入清单为空。", "empty"));

  const queueIds = new Set(queue.map(item => item.id));
  const records = new Map(entries.map(item => [item.id, item]));
  const savedCards = new Map((state.report.game_locations?.imported || []).map(card => [card.candidate_id, card]));
  const statuses = {committed: "已导入", failed: "写入中断，可重试", copying: "复制中断，可重试",
    ready: "提交中断，可重试", conflict: "存档冲突", reverted: "已撤销新增"};
  const columns = ["涂装标题", "状态", "车辆名称", "作者", "文件名"];
  const group = node("section", null, "import-list");
  group.setAttribute("aria-label", "涂装清单");
  const columnHeadings = node("div", null, "import-columns");
  columnHeadings.setAttribute("aria-hidden", "true");
  columnHeadings.append(...columns.map(title => node("span", title)));
  const list = node("ul", null, "no-margin");
  list.setAttribute("role", "list");
  group.append(columnHeadings, list);
  for (const item of candidates) {
    const record = records.get(item.id);
    const pending = queueIds.has(item.id);
    if (!record && !pending) continue;
    const row = node("li");
    const saved = savedCards.get(item.id);
    const edit = record?.author_edit;
    const recordedAuthor = record?.author_restored ? edit?.before?.name : record?.author ?? edit?.after?.name;
    const targetName = record?.target_name || item.target_name;
    let fileField = targetName;
    if (record?.target_path && ["committed", "reverted"].includes(record.status)) {
      const changes = Object.keys(record.sha256).sort().map(path => ({path, change: "added"}));
      fileField = withHelp(button(targetName, () => showFileChanges("本条导入时新增的文件", record.target_path, changes)),
        "查看这份涂装导入时新增的文件。");
      fileField.setAttribute("aria-haspopup", "dialog");
    }
    const fields = detailFields([
      [columns[0], node("strong", saved?.name || item.card?.name || record?.name || "（无涂装标题）")],
      [columns[1], statuses[record?.status] || "待导入"],
      [columns[2], item.car_name || `CarID ${formatCarid(item.carid)}（暂无车型名称）`],
      [columns[3], authorValue(saved?.author ?? item.card?.author ?? recordedAuthor)],
      [columns[4], fileField],
    ]);
    fields.className = "import-columns";
    row.append(fields);
    if (record?.status === "committed") {
      if (record.author_restored) row.append(node("p", "已还原原始作者", "subtle"));
      const actions = node("div", null, "actions");
      const disabled = state.busy || Boolean(blocked);
      actions.append(withHelp(button("撤销新增", () => previewRestore("remove", item.id), "danger", disabled),
        "预览移出这一份已导入涂装的影响。"));
      if (record.author_edit && !record.author_restored) {
        actions.append(withHelp(button("仅还原作者", () => previewRestore("author", item.id), null, disabled),
          "预览当前作者和还原后的作者信息。"));
      }
      row.append(actions);
    }
    if (record?.error) row.append(errorDetails("写入异常", record.error));
    list.append(row);
  }
  if (list.childElementCount) workspace.append(group);
}

function previewRestore(kind, id) {
  requestReview({action: "preview_restore", restore_kind: kind, candidate_id: id});
}

function showRestorePreview(preview) {
  const titles = {full: "恢复全量备份", remove: "撤销单条新增", author: "仅还原作者"};
  const descriptions = {
    full: preview.save_is_copy
      ? "所选存档副本会恢复到备份的时间点。此后对该副本的更改会回退。恢复前的目录会单独保留。"
      : "整个账号会恢复到所选备份的时间点。此后的游戏进度、涂装及其他存档变更会回退。恢复前的账号目录会单独保留。",
    remove: "请先关闭 FH6。工具会将这份涂装移出存档并单独保留其目录。",
    author: "将作者名和两处身份字段还原为下载时的值，保留当前其他内容。",
  };
  const heading = node("h2", titles[preview.action]);
  heading.id = "restore-dialog-title";
  const header = node("div", null, "comparison-head");
  const cancel = button("取消", () => restoreDialog.close());
  cancel.autofocus = true;
  header.append(heading, cancel);
  const fields = [[preview.action === "full" ? "将替换的目录" : "目标", preview.target]];
  if (preview.backup_created_at) fields.push(["全量备份时间", new Date(preview.backup_created_at).toLocaleString()]);
  if (preview.backup_manifest) fields.push(["全量备份清单", preview.backup_manifest]);
  restoreDialog.replaceChildren(header, node("p", descriptions[preview.action], preview.action === "full" ? "alert" : null),
    detailFields(fields));
  if (preview.before) {
    const diff = node("div", null, "author-diff");
    diff.append(authorSnapshot("当前作者", preview.before), authorSnapshot("还原后", preview.after));
    restoreDialog.append(diff);
  }
  if (preview.change_count) {
    const changeLabels = preview.action === "full" ? {added: "补回", removed: "移出", modified: "恢复原版"}
      : {added: "已新增", removed: "已缺失", modified: "已修改"};
    const summary = preview.action === "full" ? "查看恢复将变更的文件" : "查看导入后已有的文件变动";
    restoreDialog.append(changesButton(summary, preview.target, preview.changes, changeLabels));
  } else if (preview.action === "full") {
    restoreDialog.append(node("p", "存档已与所选全量备份一致。"));
  }
  if (preview.operation_changes) restoreDialog.append(changesButton("查看本次恢复将变更的文件",
    preview.target, preview.operation_changes));
  restoreDialog.append(button("确认" + titles[preview.action], () => {
    restoreDialog.close();
    requestReview({action: "commit_restore", restore_kind: preview.action, candidate_id: preview.candidate_id,
      token: preview.token, confirmed: true});
  }, "primary", preview.action === "full" && !preview.change_count));
  restoreDialog.showModal();
}

function render() {
  hideHoverPreview();
  if (!state.report) return;
  const {phase} = state.report;
  const isBatch = phase === "batch";
  const isMetadata = phase === "metadata";
  const isImport = phase === "import";
  const historyOnly = Boolean(state.report.history_only);
  const scan = state.report.scan;
  const scanPanel = document.querySelector("#scan-summary");
  if (!scan.errors.length) scanPanel.open = false;
  scanPanel.hidden = !scan.errors.length;
  document.querySelector("#scan-count").textContent = scan.candidate_count
    ? `解包候选 ${scan.candidate_count} 份，处理错误 ${scan.errors.length} 项`
    : `没有可用的候选涂装，处理错误 ${scan.errors.length} 项`;
  const errorList = document.querySelector("#scan-errors");
  errorList.replaceChildren();
  for (const error of scan.errors) {
    const sources = [error.source_archive, ...(error.nested_archives || []), error.directory_path]
      .filter(part => part && part !== ".");
    errorList.append(node("li", (sources.join(" → ") || "下载目录") + " / " + error.message));
  }
  document.querySelector("#batch").textContent = state.report.batch_id;
  document.querySelector("#save-path").hidden = !state.report.save_path;
  document.querySelector("#save-path-value").textContent = state.report.save_path || "";
  if (!notice.textContent && isImport && state.report.pending_import.length) {
    notice.textContent = "请核对待导入清单后确认写入。";
  }
  workspace.setAttribute("aria-busy", String(state.busy));
  workspace.setAttribute("aria-label", phases[phase]);
  saveNavigation.hidden = phase !== "save";
  for (const step of progressSteps) {
    if (step.dataset.phase === state.report.phase) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  }
  review.classList.toggle("batch-phase", phase !== "save");
  for (const [control, visible] of [[backToBatch, phase === "save"], [backToSave, isMetadata],
    [openMetadata, phase === "save"], [backToMetadata, isImport && !historyOnly], [openImport, isMetadata]]) {
    control.hidden = !visible;
    control.disabled = state.busy;
  }
  if (isBatch) renderBatch();
  else if (isMetadata) renderMetadata();
  else if (isImport) renderImport();
  else {
    renderList();
    renderWorkspace();
    if (state.report.game_locations) workspace.append(renderGameLocations(state.report.game_locations));
  }
}

const historyView = new URLSearchParams(location.search).get("history") === "1";
const homeLink = document.querySelector("#back-to-home");
homeLink.hidden = !/\/review\/[^/]+\/$/.test(location.pathname);
document.querySelector("#back-to-review").hidden = !historyView;

async function requestReview(choice) {
  if (state.busy) return;
  const locating = choice?.action === "locate";
  const comparing = choice?.action === "preview_restore" && choice.restore_kind === "compare";
  state.busy = refresh.disabled = true;
  for (const control of [backToBatch, backToSave, openMetadata, backToMetadata, openImport]) control.disabled = true;
  workspace.setAttribute("aria-busy", "true");
  for (const control of document.querySelectorAll("#review button, #review select, #batch-comparison button")) {
    control.disabled = true;
  }
  notice.textContent = "";
  notice.className = "";
  state.locationNotice = null;
  if (locating) document.querySelector("#location-status")?.replaceChildren("正在准备定位…");
  let failure;
  try {
    const options = choice && !comparing ? {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(choice),
    } : {};
    const route = locating ? "api/locate" : comparing ? "api/backup-difference" :
      "api/review" + (historyView ? "?history=1" : "");
    const response = await MaterialUI.request(route, options);
    const report = await MaterialUI.readJSON(response);
    if (locating) {
      state.locationNotice = {text: report.message};
      if (report.session) {
        state.locationSession = report.session;
        state.report.game_locations.calibration_ready = report.calibration?.ready;
      } else if (choice.method === "complete") {
        const locations = state.report.game_locations;
        locations.completed ||= {};
        locations.completed[report.completion_key] = report.completed_session;
        state.locationSession = null;
        state.locationNotice = null;
      }
      return;
    }
    if (comparing) {
      showFileChanges("当前存档与备份的差异", report.target, report.changes,
        {added: "存档已新增", removed: "存档已缺失", modified: "存档已修改"}, "没有文件变更。");
      return;
    }
    if (state.report && state.report.phase !== report.phase) {
      state.id = state.comparison = null;
      state.filter = "review";
      state.selection = [];
      if (batchDialog.open) batchDialog.close();
    }
    state.report = report;
    if (report.import_notice) {
      if (report.import_notice.error) notice.replaceChildren(errorDetails("操作未能完成", report.import_notice.text));
      else notice.textContent = report.import_notice.text;
      const details = report.import_notice.file_changes;
      if (details) notice.append(changesButton("查看本次文件变更", details.target, details.changes));
    } else if (report.restore_preview) {
      showRestorePreview(report.restore_preview);
    } else if (choice) {
      const messages = {
        reset: "审核决定已重置。",
        complete_batch: "同批审核已完成。",
        reopen_batch: "已返回同批审核。",
        reopen_save: "已返回存档审核。",
        open_metadata: "已打开待导入清单的元数据预览。",
        open_import: "请核对待导入清单后确认写入。",
        reopen_metadata: "已返回元数据预览。",
        edit_author: "暂存 header 和 C_livery 的作者身份已同步并通过校验。",
        restore_author: "暂存 header 和 C_livery 已恢复为原始内容。",
      };
      notice.textContent = messages[choice.action] || "审核决定已保存。";
    }
  } catch (error) {
    if (locating) {
      state.locationNotice = {text: error.message, error: true};
    } else {
      failure = errorDetails(comparing ? "比较存档与备份失败" : choice ? "审核操作失败" : "审核批次读取失败", error.message);
      notice.replaceChildren(failure);
    }
  } finally {
    state.busy = refresh.disabled = false;
    workspace.setAttribute("aria-busy", "false");
    if (!state.report) workspace.replaceChildren(node("p", "无法读取审核批次。", "empty"));
    render();
    if (failure && batchDialog.open) batchDialog.prepend(failure);
    if (!choice && historyView && location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }
}

withHelp(backToBatch, "回到同批卡片墙。再次完成同批审核后，可继续存档审核。");
withHelp(backToSave, "回到存档审核，调整待导入清单。");
withHelp(openMetadata, "预览待导入涂装，逐条选择是否编辑作者。");
withHelp(backToMetadata, "回到元数据预览，可调整待导入涂装的作者。");
withHelp(openImport, "检查同步状态，核对写入目标和清单。");
withHelp(refresh, "重新读取当前阶段，更新待导入清单、同步状态和游戏内位置。");
refresh.addEventListener("click", () => requestReview());
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshLocations(); });
setInterval(() => { if (!document.hidden) refreshLocations(); }, 2500);
backToBatch.addEventListener("click", () => requestReview({action: "reopen_batch"}));
backToSave.addEventListener("click", () => requestReview({action: "reopen_save"}));
openMetadata.addEventListener("click", () => requestReview({action: "open_metadata"}));
backToMetadata.addEventListener("click", () => requestReview({action: "reopen_metadata"}));
openImport.addEventListener("click", () => requestReview({action: "open_import"}));
batchDialog.addEventListener("close", () => {
  const previous = state.selection.at(-1);
  batchDialog.replaceChildren();
  state.selection = [];
  if (state.report?.phase === "batch") renderBatch(previous);
});
requestReview();
