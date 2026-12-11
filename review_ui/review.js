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
  ["all", "全部", () => true],
  ["review", "待核对", item => Boolean(item.old_version_error)
    || ["review", "blocked_save", "blocked_batch", "invalid_stage", "unavailable_save"].includes(item.status)],
  ["pending_import", "待导入", item => item.status === "pending_import"],
];
const state = {
  report: null, id: null, filter: "review", busy: false, comparison: null,
  oldDraft: null, selection: [], showOtherCandidates: false, locationNotice: null,
};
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
const candidateSearch = document.querySelector("#candidate-search");
const candidateList = document.querySelector("#candidates");
const progressSteps = document.querySelectorAll(".review-progress li");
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
  if (sources.length === 1) return node("span", state.report.source_root + "\\" + sources[0]);
  const list = node("ul", null, "source-paths");
  for (const text of sources) list.append(node("li", state.report.source_root + "\\" + text));
  return list;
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

function candidateName(item) {
  return item.card?.name?.trim() ? item.card.name : item.target_name;
}

function candidateModel(item) {
  return item.car_name || (item.carid == null ? "车型未知" : `车辆 ID ${formatCarid(item.carid)}`);
}

function candidateBadge(item) {
  const badge = node("span", labels[item.status], "ui-badge");
  if (item.save_conflict || item.batch_conflicts.length || item.old_version_error || item.reason) {
    badge.dataset.tone = "warning";
  } else if (item.status === "pending_import") badge.dataset.tone = "active";
  else if (item.status === "imported") badge.dataset.tone = "success";
  return badge;
}

function reviewWarning(title, ...details) {
  const warning = node("div", null, "ui-notice review-warning");
  warning.dataset.tone = "warning";
  warning.append(node("strong", title), ...details);
  return warning;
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

function showCard(card, {title, source, tools = [], actions = [], fields = []}) {
  const element = node("article", null, "card compare-card ui-panel no-margin");
  const toolbar = node("div", null, "card-toolbar");
  toolbar.append(node("h3", title), ...tools);
  const media = node("div", null, "review-media");
  const image = imageFor(card, {preview: true});
  if (image.matches("button")) image.dataset.reviewFocus = "image-" + title;
  media.append(image);
  const body = node("div", null, "card-body");
  const technical = node("details", null, "path-disclosure card-details");
  const summary = node("summary", "技术详情");
  summary.dataset.reviewFocus = "details-" + title;
  technical.append(summary, detailFields([
    ...fields,
    ["header 身份字段", identityValue(card.header_author_identity)],
    ["C_livery 身份字段", identityValue(card.body_author_identity)],
    ["目录", card.target_name],
    ["来源", source],
  ]));
  body.append(node("h4", card.name?.trim() ? card.name : card.target_name),
    detailFields([["作者", authorValue(card.author)]]), ...actions);
  if (card.header_author_identity != null && card.body_author_identity != null
      && card.header_author_identity !== card.body_author_identity) {
    technical.append(node("p", "header 与 C_livery 的作者身份字段不同。", "subtle danger"));
  }
  body.append(technical);
  if (card.metadata_error) body.append(errorDetails("元数据读取失败", card.metadata_error));
  element.append(toolbar, media, body);
  return element;
}

function vinylScore(score) {
  return score < 100 && score >= 99.995 ? ">99.99%" : percent.format(score / 100);
}

function nameAndVersion(name, sources = []) {
  const version = /(?:\bver(?:sion)?\.?\s*|v\s*|第\s*)(\d+(?:\.\d+)*)(?:\s*版)?(?![\d\w])/i;
  const text = (name ?? "").normalize("NFKC");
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

function selectCandidate(id) {
  if (state.id === id) return;
  state.id = id;
  state.comparison = state.oldDraft = null;
}

function renderList() {
  const selector = document.querySelector("#filters");
  const {candidates} = state.report;
  const normalize = value => String(value ?? "").normalize("NFKC").toLocaleLowerCase();
  const terms = normalize(candidateSearch.value).trim().split(/\s+/).filter(Boolean);
  const matches = terms.length ? candidates.filter(item => {
    const text = [item.card?.name, item.car_name, item.card?.author, item.id, item.target_name,
      item.card?.target_name, item.carid, formatCarid(item.carid)].map(normalize).join(" ");
    return terms.every(term => text.includes(term));
  }) : candidates;

  const stats = document.querySelector("#candidate-stats");
  stats.replaceChildren();
  for (const status of ["review", "pending_import", "skipped"]) {
    const value = node("div");
    value.append(node("dt", labels[status]), node("dd", String(candidates.filter(item => item.status === status).length)));
    stats.append(value);
  }

  selector.replaceChildren();
  for (const [key, label, includes] of filters) {
    const element = button(`${label} ${matches.filter(includes).length}`, () => {
      state.filter = key;
      renderSave();
    }, "border ui-action compact", state.busy);
    element.dataset.reviewFocus = "filter-" + key;
    element.setAttribute("aria-pressed", String(key === state.filter));
    selector.append(element);
  }
  const items = matches.filter(filters.find(([key]) => key === state.filter)[2]);
  if (!items.some(item => item.id === state.id)) {
    selectCandidate(items[0]?.id ?? null);
  }
  const count = document.querySelector("#candidate-count");
  const countText = `显示 ${items.length} 份（本批 ${candidates.length} 份）`;
  if (count.textContent !== countText) count.textContent = countText;
  candidateList.replaceChildren();
  for (const item of items) {
    const element = button(null, () => {
      const previous = state.id;
      selectCandidate(item.id);
      renderSave(element, previous);
    }, "candidate border", state.busy);
    element.dataset.reviewFocus = "candidate-" + item.id;
    element.setAttribute("aria-current", String(item.id === state.id));
    element.append(node("strong", candidateName(item)), node("span", candidateModel(item), "subtle"), candidateBadge(item));
    candidateList.append(element);
  }
  if (!items.length) candidateList.append(node("p", candidates.length ? "无匹配涂装" : "本批没有候选涂装", "ui-empty"));
  return items;
}

function deleteButton(item) {
  const trigger = button("删除暂存副本", () => showDeleteConfirmation(item), "border text-danger ui-action compact", state.busy);
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.dataset.reviewFocus = "delete-" + item.id;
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
  const action = button(excluded ? "恢复审核" : "不导入", () => requestReview({
    candidate_id: item.id, action: excluded ? "reset" : "skip",
  }), "border ui-action compact", state.busy);
  action.dataset.reviewFocus = "exclude-" + item.id;
  return action;
}

function comparisonDetails(comparison, candidate, scoreOutlet) {
  const detail = node("div", null, "diff");
  const vinyl = comparison.vinyl_similarity;
  const score = scoreOutlet || node("div", null, "comparison-score");
  const details = node("details", null, "comparison-details");
  const title = node("summary", "比较详情");
  title.dataset.reviewFocus = "compare-details";
  details.replaceChildren(title);
  score.replaceChildren(node("h3", "纹饰相似度"));
  if (Number.isFinite(vinyl?.score)) {
    score.append(node("strong", vinylScore(vinyl.score), vinyl.score === 100 ? "full-score" : ""));
    details.append(detailFields([["左侧纹饰", `${vinyl.candidate_layers} 层`],
      ["右侧纹饰", `${vinyl.comparison_layers} 层`], ["匹配纹饰", `${vinyl.matching} 层`]]));
  } else {
    const errors = [candidate.vinyl_error, comparison.card.vinyl_error].filter(Boolean);
    score.append(node("strong", "无法计算"), node("p", errors.length ? "纹饰读取失败，请查看比较详情。" : "两份涂装均无纹饰。", "subtle"));
    for (const error of new Set(errors)) details.append(node("p", error, "subtle"));
  }
  if (!scoreOutlet) detail.append(score);
  const fields = [];
  if (comparison.same_files.length) {
    fields.push(["相同文件", comparison.same_files.join("、")]);
  }
  if (comparison.unavailable_files.length) {
    fields.push(["无法读取的文件", comparison.unavailable_files.join("、")]);
  }
  if (comparison.same_author) {
    fields.push(["作者对照", comparison.author_identity_differs ? "作者同名，身份字段不同" : "同一作者"]);
  }
  if (fields.length) details.append(detailFields(fields));
  if (details.childElementCount > 1) detail.append(details);
  if (comparison.directory_conflict) detail.append(reviewWarning("两份涂装使用同一目标目录",
    node("code", comparison.card.target_name)));
  return detail;
}

function renderBatchDialog(candidates, focusKey) {
  const [left, right] = state.selection.map(id => candidates.get(id));
  const comparison = left?.comparisons.find(other => other.candidate_id === right?.id);
  if (!comparison) {
    if (batchDialog.open) batchDialog.close();
    return;
  }
  const heading = node("div", null, "workspace-head");
  const close = button("关闭", () => batchDialog.close(), "border ui-action compact");
  close.autofocus = true;
  close.dataset.reviewFocus = "close-comparison";
  heading.append(node("h2", "同批涂装对照"), close);
  const pair = node("div", null, "compare-grid");
  for (const [title, item] of [["左侧涂装", left], ["右侧涂装", right]]) {
    pair.append(showCard(item.card, {title, source: sourcesFor(item), actions: [exclusionButton(item)],
      fields: [["候选编号", item.id], ["删除操作", deleteButton(item)]]}));
  }
  batchDialog.replaceChildren(heading, pair, comparisonDetails(comparison, left.card));
  if (!batchDialog.open) batchDialog.showModal();
  else if (focusKey) restoreReviewFocus(batchDialog, focusKey, close);
}

function galleryCard(item, candidates, openDetails) {
  const card = node("article", null, "card gallery-card ui-panel no-margin");
  const body = node("div", null, "card-body");
  const head = node("div", null, "gallery-card-head");
  const directory = item.card?.target_name || item.target_name;
  const name = candidateName(item);
  const selected = state.selection.includes(item.id);
  card.classList.toggle("gallery-card-selected", selected);
  head.append(node("h4", name), candidateBadge(item));
  body.append(head);
  const inactive = ["removed", "imported", "reverted"].includes(item.status);
  const model = candidateModel(item);
  const author = item.card && !["imported", "reverted"].includes(item.status) ? authorValue(item.card.author) : "无法读取";
  const fields = detailFields([["车型", model], ["作者", author]]);
  fields.className = "gallery-card-fields no-margin";
  body.append(fields);
  const technical = node("details", null, "path-disclosure");
  const technicalFields = [
    ["候选编号", item.id],
    ["涂装名称", name], ["车型", model], ["作者", typeof author === "string" ? author : author.cloneNode(true)],
    ["目标目录", directory], ["来源", sourcesFor(item)],
  ];
  if (item.car_name) technicalFields.push(["车辆 ID", formatCarid(item.carid)]);
  if (item.card && !inactive) {
    technicalFields.push(["header 身份字段", identityValue(item.card.header_author_identity)],
      ["C_livery 身份字段", identityValue(item.card.body_author_identity)]);
  }
  if (!inactive) technicalFields.push(["暂存副本", deleteButton(item)]);
  const details = node("summary", "详情");
  details.dataset.reviewFocus = "gallery-details-" + item.id;
  technical.open = openDetails.has(details.dataset.reviewFocus);
  technical.append(details, detailFields(technicalFields));
  if (item.batch_conflicts.length) body.append(node("p", "同名目录冲突", "gallery-alert danger"));
  if (item.reason) body.append(errorDetails(labels[item.status], item.reason));
  else if (item.card?.metadata_error) body.append(errorDetails("元数据读取失败", item.card.metadata_error));
  if (!inactive) {
    const actions = node("div", null, "ui-action-row gallery-actions");
    const first = candidates.get(state.selection[0]);
    const compare = button(null, () => {
      state.selection = state.selection.includes(item.id)
        ? state.selection.filter(id => id !== item.id) : [...state.selection.slice(-1), item.id];
      renderBatch(compare);
    }, "border ui-action compact", state.busy || !item.comparisons.length || Boolean(first && first.carid !== item.carid));
    const check = node("span", "check", "ui-icon");
    check.setAttribute("aria-hidden", "true");
    check.hidden = !selected;
    compare.append(check, node("span", selected ? "已选对照" : "对照"));
    compare.dataset.reviewFocus = "compare-" + item.id;
    compare.setAttribute("aria-pressed", String(selected));
    actions.append(compare, exclusionButton(item));
    body.append(actions);
  }
  body.append(technical);
  const media = node("div", null, "review-media");
  const image = item.card && !inactive ? imageFor(item.card, {preview: true}) : node("div", "无缩略图", "image-placeholder");
  if (image.matches("button")) image.dataset.reviewFocus = "gallery-image-" + item.id;
  media.append(image);
  card.append(media, body);
  return card;
}

function galleryGrid(ids, candidates, openDetails) {
  const grid = node("div", null, "gallery-grid");
  for (const id of ids) grid.append(galleryCard(candidates.get(id), candidates, openDetails));
  return grid;
}

function renderBatch(focus = document.activeElement, returnFocus) {
  hideHoverPreview();
  const {candidates: items, batch_conflicts: conflicts, batch_groups: sections} = state.report;
  const candidates = new Map(items.map(item => [item.id, item]));
  state.selection = state.selection.filter(id => candidates.get(id)?.comparisons.length);
  const previousContent = workspace.querySelector(".batch-content");
  const scroll = previousContent?.scrollTop ?? 0;
  const openDetails = openReviewDetails(previousContent);
  state.showOtherCandidates = previousContent?.querySelector(".gallery-other")?.open ?? state.showOtherCandidates;
  const focusKey = workspace.contains(focus) ? focus.dataset.reviewFocus : null;
  const dialogFocusKey = batchDialog.contains(focus) ? focus.dataset.reviewFocus : null;

  const heading = node("div", null, "workspace-head batch-heading");
  const title = node("div");
  const stats = node("div", null, "batch-stats");
  stats.append(node("span", `保留 ${items.filter(item => item.status === "retained").length} 份`),
    node("span", `不导入 ${items.filter(item => item.status === "skipped").length} 份`));
  title.append(node("h2", "同批审核"), stats);
  const selection = node("div", null, "ui-action-row batch-selection");
  selection.setAttribute("role", "status");
  if (state.selection.length === 1) {
    const first = candidates.get(state.selection[0]);
    const prompt = node("p", null, "subtle");
    prompt.append(node("strong", "已选「" + candidateName(first) + "」"), node("span", "请选择另一份同车型涂装。"));
    const cancel = button("取消选择", () => { state.selection = []; renderBatch(cancel, "compare-" + first.id); },
      "border ui-action compact", state.busy);
    selection.append(prompt, cancel);
  }
  const phaseActions = node("div", null, "ui-action-row batch-actions");
  const next = button("进入存档审核", () => requestReview({action: "complete_batch"}), "primary ui-action", state.busy || conflicts.length > 0);
  next.dataset.reviewFocus = "complete-batch";
  if (conflicts.length) {
    const blocked = node("p", `请先处理 ${conflicts.length} 组同名目录冲突。`, "danger");
    blocked.id = "batch-gate";
    next.setAttribute("aria-describedby", blocked.id);
    phaseActions.append(blocked);
  }
  phaseActions.append(next);
  heading.append(title, selection, phaseActions);

  const content = node("div", null, "batch-content");
  if (!items.length) content.append(node("p", "本批没有候选涂装", "ui-empty"));
  const unresolved = [];
  const resolved = [];
  const similar = [];
  const otherIds = [];
  for (const section of sections) {
    otherIds.push(...section.other);
    for (const ids of section.conflicts) {
      const target = ids.some(id => candidates.get(id).batch_conflicts.length) ? unresolved : resolved;
      target.push({ids, directory: candidates.get(ids[0]).target_name});
    }
    for (const ids of section.similar) similar.push({ids});
  }
  for (const [label, groups] of [["待处理同名冲突", unresolved], ["相似涂装", similar], ["同名目录记录", resolved]]) {
    if (!groups.length) continue;
    const area = node("section", null, "gallery-section");
    area.append(node("h3", label));
    if (groups === similar) area.append(node("p", `纹饰相似度至少 ${state.report.similarity_threshold}%`, "subtle"));
    for (const {ids, directory} of groups) {
      const group = node("div", null, "gallery-group");
      group.append(node("h4", candidateModel(candidates.get(ids[0]))));
      if (directory) group.append(node("code", directory, "gallery-directory"));
      group.append(galleryGrid(ids, candidates, openDetails));
      area.append(group);
    }
    content.append(area);
  }
  if (otherIds.length) {
    const area = node("details", null, "gallery-section gallery-other");
    const summary = node("summary", `其他候选（${otherIds.length} 份）`);
    summary.dataset.reviewFocus = "other-candidates";
    area.append(summary);
    area.open = state.showOtherCandidates;
    const addCards = () => {
      if (area.open && area.childElementCount === 1) area.append(galleryGrid(otherIds, candidates, openDetails));
    };
    area.addEventListener("toggle", () => {
      if (!area.isConnected) return;
      state.showOtherCandidates = area.open;
      addCards();
    });
    addCards();
    content.append(area);
  }
  workspace.replaceChildren(heading, content);
  content.scrollTop = scroll;
  renderBatchDialog(candidates, dialogFocusKey);
  if (!batchDialog.open && (returnFocus || focusKey)) {
    restoreReviewFocus(workspace, returnFocus || focusKey, next.disabled ? refresh : next);
  }
}

function renderSaveComparison(item, controls, content) {
  const comparisons = [...item.comparisons];
  const deleteAction = deleteButton(item);
  const pair = node("div", null, "compare-grid");
  pair.append(showCard(item.card, {title: "新涂装", source: sourcesFor(item), fields: [
    ["候选编号", item.id], ["车辆 ID", formatCarid(item.carid)], ["暂存副本", deleteAction],
  ]}));
  content.append(pair);
  if (!comparisons.length) {
    const empty = node("section", null, "compare-empty ui-panel");
    empty.append(node("h3", "已有涂装"), node("p", "没有同车型的存档涂装", "review-media subtle"));
    pair.append(empty);
    return;
  }
  sortComparisons(item, comparisons);
  const picker = node("select");
  picker.id = "save-comparison-picker";
  picker.dataset.reviewFocus = "picker";
  picker.disabled = state.busy;
  for (const other of comparisons) {
    const score = Number.isFinite(other.vinyl_similarity?.score) ? vinylScore(other.vinyl_similarity.score) : "无纹饰评分";
    const name = other.card.name?.trim() ? other.card.name : other.card.target_name;
    const option = node("option", `${other.directory_conflict ? "同名冲突　" : ""}${name}（${score}）`);
    if (other.vinyl_similarity?.score === 100) option.className = "full-score";
    option.value = other.card.target_name;
    picker.append(option);
  }
  const preferred = comparisons.find(other => other.card.target_name === state.comparison)
    ?? comparisons.find(other => other.card.target_name === controls.oldDirectory);
  if (preferred) picker.value = preferred.card.target_name;

  const details = node("div");
  const score = node("div", null, "comparison-score save-score");
  pair.before(score);
  content.append(details);
  const sourceControl = node("div", null, "compare-picker");
  const pickerLabel = node("label", `存档对照（${comparisons.length} 份）`, "subtle");
  pickerLabel.htmlFor = picker.id;
  const pickerField = node("div", null, "field border no-margin");
  pickerField.append(picker);
  sourceControl.append(pickerLabel, pickerField);
  function showSelected() {
    const selected = comparisons.find(other => other.card.target_name === picker.value);
    const {card} = selected;
    const name = card.target_name;
    const updateMark = () => {
      const pressed = controls.oldDirectory === name;
      mark.setAttribute("aria-pressed", String(pressed));
      markLabel.textContent = pressed ? "已标记待删除" : "标记为待删除";
      if (controls.oldDirectory) {
        const marked = comparisons.find(other => other.card.target_name === controls.oldDirectory)?.card;
        controls.summary.replaceChildren(node("strong", "待删除旧版"),
          node("span", marked?.name?.trim() ? marked.name : controls.oldDirectory),
          node("span", "请在游戏中手动删除。", "subtle"));
      } else controls.summary.replaceChildren();
    };
    const mark = button("标记为待删除", () => {
      controls.oldDirectory = controls.oldDirectory === name ? null : name;
      controls.oldSha256 = controls.oldDirectory ? card.sha256 : null;
      state.oldDraft = {old_directory: controls.oldDirectory, old_sha256: controls.oldSha256};
      updateMark();
      controls.approve.disabled = controls.blocked || (controls.requiresOldChoice && !controls.oldDirectory);
    }, "border ui-action compact mark-old", controls.blocked || Boolean(card.unavailable_files.length));
    const markIcon = node("span", "check", "ui-icon");
    markIcon.setAttribute("aria-hidden", "true");
    const markLabel = node("span");
    mark.replaceChildren(markIcon, markLabel);
    mark.dataset.reviewFocus = "mark-old";
    updateMark();
    const markArea = node("div", null, "mark-old-area");
    markArea.append(mark);
    if (card.unavailable_files.length) markArea.append(node("p", "部分文件无法读取，无法标记待删除。", "subtle danger"));
    else if (!controls.blocked) markArea.append(node("p", "加入待导入时保存标记。", "subtle"));
    const savedCard = showCard(card, {title: "已有涂装", source: state.report.save_path + "\\" + name,
      tools: [sourceControl], actions: [markArea]});
    if (pair.children.length === 2) pair.lastElementChild.replaceWith(savedCard);
    else pair.append(savedCard);
    details.replaceChildren(comparisonDetails(selected, item.card, score));
  }
  picker.addEventListener("change", () => {
    state.comparison = picker.value;
    showSelected();
    picker.focus({preventScroll: true});
  });
  showSelected();
}

function renderSaveCandidate(item, content, actions) {
  const heading = node("div", null, "workspace-head");
  const identity = node("div");
  const name = node("h2", candidateName(item));
  identity.append(name, node("p", candidateModel(item), "subtle"));
  heading.append(identity, candidateBadge(item));
  content.append(heading);

  if (["imported", "reverted", "unavailable_save"].includes(item.status)) {
    if (item.reason) content.append(reviewWarning(labels[item.status], node("p", item.reason)));
    content.append(detailFields([["目标目录", item.target_name], ["来源", sourcesFor(item)]]));
    return;
  }
  if (item.status === "removed") {
    content.append(showCard(item.card, {title: labels.removed, source: sourcesFor(item), fields: [["候选编号", item.id]]}));
    return;
  }
  if (item.save_conflict) {
    content.append(reviewWarning("存档目标目录冲突", node("p", "存档已有同名目录，无法加入待导入。"),
      node("code", state.report.save_path + "\\" + item.save_conflict)));
  }
  if (item.batch_conflicts.length) {
    content.append(reviewWarning("批次目标目录冲突", node("p", "请返回同批审核，为同名目录保留一份涂装。"),
      node("code", item.target_name), errorDetails("冲突候选", item.batch_conflicts.join("、"))));
  }
  if (item.status === "invalid_stage") {
    const warning = reviewWarning(labels[item.status], node("p", "暂存文件缺失或已变化，无法加入待导入。"));
    if (item.reason) warning.append(errorDetails("查看暂存文件异常详情", item.reason));
    content.append(warning);
  } else if (item.reason) {
    content.append(errorDetails(labels[item.status], item.reason));
  }
  const requiresOldChoice = Boolean(item.old_version_error);
  const mark = state.oldDraft || (requiresOldChoice ? null : state.report.decisions[item.id]);
  const controls = {
    oldDirectory: mark?.old_directory ?? null, oldSha256: mark?.old_sha256 ?? null, requiresOldChoice,
    summary: node("div", null, "decision-summary"),
    blocked: state.busy || Boolean(item.save_conflict || item.batch_conflicts.length)
      || item.status === "invalid_stage" || item.status === "skipped",
  };
  if (requiresOldChoice) content.append(reviewWarning("旧版涂装校验失败", node("p", item.old_version_error)));
  controls.approve = button("加入待导入", () => requestReview({
    candidate_id: item.id, action: "approve", old_directory: controls.oldDirectory ?? null,
    old_sha256: controls.oldSha256,
  }), "primary ui-action", controls.blocked || (requiresOldChoice && !controls.oldDirectory));
  controls.approve.dataset.reviewFocus = "approve";
  controls.summary.setAttribute("aria-live", "polite");
  const decisions = node("div", null, "ui-action-row");
  if (item.action && item.status !== "skipped") {
    const reset = button(requiresOldChoice ? "清除待删除标记" : "重置审核决定",
      () => requestReview({candidate_id: item.id, action: "reset"}),
      "border ui-action compact", state.busy);
    reset.dataset.reviewFocus = "reset";
    decisions.append(reset);
  }
  decisions.append(exclusionButton(item), controls.approve);
  actions.append(controls.summary, decisions);
  if (item.card) renderSaveComparison(item, controls, content);
  else {
    const details = node("details", null, "path-disclosure");
    details.append(node("summary", "技术详情"), detailFields([["候选编号", item.id],
      ["目标目录", item.target_name], ["来源", sourcesFor(item)], ["暂存副本", deleteButton(item)]]));
    content.append(details);
  }
}

function renderSave(focus = document.activeElement, previousId = state.id) {
  hideHoverPreview();
  const listScroll = candidateList.scrollTop;
  const previousContent = workspace.querySelector(".save-detail");
  const detailScroll = previousContent?.scrollTop ?? 0;
  const openDetails = openReviewDetails(previousContent);
  const focusKey = review.contains(focus) && focus !== candidateSearch ? focus.dataset.reviewFocus : null;
  const items = renderList();
  const index = items.findIndex(item => item.id === state.id);
  const content = node("div", null, "save-detail");
  const actionBar = node("div", null, "review-decision-bar");
  if (index < 0) {
    const hasCandidates = state.report.candidates.length > 0;
    const empty = node("div", null, "ui-empty save-empty");
    empty.append(node("h2", hasCandidates ? "无匹配涂装" : "暂无候选涂装"));
    if (hasCandidates) empty.append(button("清除筛选", () => {
      candidateSearch.value = "";
      state.filter = "all";
      renderSave(candidateSearch);
      candidateSearch.focus({preventScroll: true});
    }, "border ui-action compact", state.busy));
    content.append(empty);
  } else {
    const navigation = node("div", null, "ui-action-row review-neighbors");
    for (const [offset, label] of [[-1, "上一份"], [1, "下一份"]]) {
      const next = items[index + offset];
      const control = button(label, () => {
        const previous = state.id;
        selectCandidate(next.id);
        renderSave(control, previous);
      }, "border ui-action compact", state.busy || !next);
      control.dataset.reviewFocus = offset < 0 ? "previous" : "next";
      navigation.append(control);
    }
    actionBar.append(navigation);
    renderSaveCandidate(items[index], content, actionBar);
  }
  if (state.report.game_locations) content.append(renderGameLocations(state.report.game_locations));
  workspace.replaceChildren(content);
  if (actionBar.childElementCount) workspace.append(actionBar);
  if (previousId === state.id) {
    for (const summary of content.querySelectorAll("details > summary[data-review-focus]")) {
      if (openDetails.has(summary.dataset.reviewFocus)) summary.parentNode.open = true;
    }
    content.scrollTop = detailScroll;
  }
  candidateList.scrollTop = listScroll;

  const selected = candidateList.querySelector('[aria-current="true"]');
  if (focusKey) restoreReviewFocus(review, focusKey, selected || candidateSearch);
  if (selected && (previousId !== state.id || !previousContent)) {
    const row = selected.getBoundingClientRect();
    const list = candidateList.getBoundingClientRect();
    if (row.top < list.top) candidateList.scrollTop += row.top - list.top - 4;
    else if (row.bottom > list.bottom) candidateList.scrollTop += row.bottom - list.bottom + 4;
  }
}

function openReviewDetails(content) {
  return new Set(Array.from(content?.querySelectorAll("details[open] > summary[data-review-focus]") || [],
    summary => summary.dataset.reviewFocus));
}

function restoreReviewFocus(scope, key, fallback) {
  const restored = scope.querySelector(`[data-review-focus="${CSS.escape(key)}"]`);
  const closed = restored?.closest("details:not([open])");
  const usable = restored && !restored.disabled && (!closed || restored === closed.firstElementChild) ? restored : null;
  (usable || fallback)?.focus({preventScroll: true});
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

function render(focus) {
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
    const entry = node("li");
    entry.append(node("strong", sources.join(" → ") || "下载目录"), node("p", error.message));
    errorList.append(entry);
  }
  document.querySelector("#batch-context").hidden = !state.report.batch_id;
  document.querySelector("#batch").textContent = state.report.batch_id;
  document.querySelector("#save-path").hidden = !state.report.save_path;
  document.querySelector("#save-path-value").textContent = state.report.save_path || "";
  if (!notice.textContent && isImport && state.report.pending_import.length) {
    notice.textContent = "请核对待导入清单后确认写入。";
  }
  workspace.setAttribute("aria-busy", String(state.busy));
  workspace.setAttribute("aria-label", phases[phase]);
  saveNavigation.hidden = phase !== "save";
  const phaseOrder = Object.keys(phases);
  for (const step of progressSteps) {
    const key = step.dataset.phase;
    const current = key === phase;
    const backup = key === "backup";
    const done = backup ? Boolean(state.report.backup_manifest) : !historyOnly && phaseOrder.indexOf(key) < phaseOrder.indexOf(phase);
    if (current) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
    step.dataset.state = done ? "done" : backup ? "missing" : "";
    const marker = step.querySelector(".step-marker");
    marker.classList.toggle("ui-icon", done || backup);
    marker.textContent = done ? "check" : backup ? "remove" : "";
    step.querySelector(".step-status").textContent = current ? "（当前阶段）" : backup
      ? (done ? "（有备份记录）" : "（无备份记录）") : done ? "（已通过）" : historyOnly ? "（未核实）" : "（尚未进入）";
  }
  review.classList.toggle("batch-phase", isBatch);
  review.classList.toggle("save-phase", phase === "save");
  const invalidMarks = phase === "save" && state.report.candidates.filter(item => item.old_version_error).length;
  const gate = document.querySelector("#metadata-gate");
  gate.hidden = !invalidMarks;
  gate.textContent = invalidMarks ? `请先核对 ${invalidMarks} 份待删除旧版。` : "";
  for (const [control, visible] of [[backToBatch, phase === "save"], [backToSave, isMetadata],
    [openMetadata, phase === "save"], [backToMetadata, isImport && !historyOnly], [openImport, isMetadata]]) {
    control.hidden = !visible;
    control.disabled = state.busy || (control === openMetadata && Boolean(invalidMarks));
  }
  if (isBatch) renderBatch(focus);
  else if (isMetadata) renderMetadata();
  else if (isImport) renderImport();
  else renderSave(focus);
}

const historyView = new URLSearchParams(location.search).get("history") === "1";
const homeLink = document.querySelector("#back-to-home");
homeLink.hidden = !/\/review\/[^/]+\/$/.test(location.pathname);
document.querySelector("#back-to-review").hidden = !historyView;

async function requestReview(choice) {
  if (state.busy) return;
  const focus = document.activeElement;
  const previousPhase = state.report?.phase;
  const locating = choice?.action === "locate";
  const comparing = choice?.action === "preview_restore" && choice.restore_kind === "compare";
  state.busy = refresh.disabled = true;
  candidateSearch.disabled = true;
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
    if (previousPhase && previousPhase !== report.phase) {
      state.selection = [];
      if (batchDialog.open) batchDialog.close();
    }
    state.oldDraft = null;
    state.report = report;
    let showCurrent = false;
    if (report.phase === "save" && choice?.candidate_id === state.id) {
      const current = report.candidates.find(item => item.id === state.id);
      if (current && !filters.find(([key]) => key === state.filter)[2](current)) {
        state.filter = "all";
        showCurrent = true;
      }
    }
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
        complete_batch: "",
        reopen_batch: "",
        reopen_save: "",
        open_metadata: "",
        open_import: "请核对待导入清单后确认写入。",
        reopen_metadata: "",
        edit_author: "暂存 header 和 C_livery 的作者身份已同步并通过校验。",
        restore_author: "暂存 header 和 C_livery 已恢复为原始内容。",
      };
      notice.textContent = messages[choice.action] ?? "审核决定已保存。";
      if (showCurrent) notice.append(" 已切换到全部候选，继续显示这份涂装。");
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
    candidateSearch.disabled = false;
    workspace.setAttribute("aria-busy", "false");
    if (!state.report) workspace.replaceChildren(node("p", "无法读取审核批次。", "empty"));
    const restoreFocus = document.activeElement === document.body || document.activeElement === focus;
    render(restoreFocus ? focus : document.activeElement);
    if (restoreFocus) {
      if (previousPhase && state.report?.phase !== previousPhase) {
        const heading = workspace.querySelector("h2");
        if (heading) { heading.tabIndex = -1; heading.focus({preventScroll: true}); }
      } else if (focus === refresh || focus === candidateSearch) focus.focus({preventScroll: true});
    }
    if (failure && batchDialog.open) batchDialog.prepend(failure);
    if (!choice && historyView && location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }
}

candidateSearch.addEventListener("input", () => renderSave());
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
  if (state.report?.phase === "batch") renderBatch(document.activeElement, previous ? "compare-" + previous : null);
});
requestReview();
