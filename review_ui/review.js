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
const resetReviewLabel = "重置审核决定";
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
const detailsDialog = document.querySelector("#livery-details");
const detailsTitle = document.querySelector("#livery-details-title");
const detailsBody = detailsDialog.querySelector(".livery-details-body");
const detailsActions = detailsDialog.querySelector(".livery-details-actions");
const hoverPreview = document.querySelector("#hover-preview");
const fullPreview = document.querySelector("#full-preview");
const fullPreviewTitle = document.querySelector("#full-preview-title");
const fullImage = fullPreview.querySelector("img");
let hoverTimer;
const {withHelp, errorDetails, errorNotice} = MaterialUI;
const generationControl = MaterialUI.generationFilter("review-generation", () => {
  const phase = state.report.phase;
  if (phase === "save") renderSave();
  if (phase === "batch") {
    renderBatch();
    workspace.querySelector(".batch-content").scrollTop = 0;
  }
  if (phase === "metadata") renderMetadata();
  generationSelect.focus({preventScroll: true});
});
const generationSelect = generationControl.querySelector("select");
generationSelect.dataset.reviewFocus = "generation";

function matchesGeneration(item) {
  return !generationSelect.value || candidateGeneration(item)?.status === generationSelect.value;
}

function candidateGeneration(item) {
  if (!item.card && item.status === "invalid_stage") return {status: "unknown", error: item.reason};
  return item.card?.generation;
}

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
  if (typeof hoverPreview.hidePopover === "function" && hoverPreview.matches(":popover-open")) hoverPreview.hidePopover();
}

function showHoverPreview(img) {
  const trigger = img.parentElement;
  if (!trigger?.isConnected || !trigger.matches(":hover") || !img.naturalWidth || fullPreview.open) return;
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
  (trigger.closest("dialog[open]") || document.body).append(hoverPreview);
  hoverPreview.style.width = width + "px";
  hoverPreview.style.left = Math.max(gap, Math.min(left, viewWidth - width - gap)) + "px";
  hoverPreview.style.top = Math.max(gap, Math.min(top, viewHeight - height - gap)) + "px";
  hoverPreview.src = img.currentSrc;
  hoverPreview.showPopover();
}

function imageFor(card) {
  const reason = card.file_errors?.["bigThumb.webp"];
  if (reason) return errorDetails("缩略图读取失败", reason);
  if (!card.thumbnail) return node("div", "无缩略图", "image-placeholder");
  const name = card.name?.trim() ? card.name : card.target_name;
  const img = node("img", null, "responsive");
  img.alt = name + "的缩略图";
  img.decoding = "async";
  img.loading = "lazy";
  const trigger = button("", () => {
    hideHoverPreview();
    fullPreviewTitle.textContent = name;
    fullImage.alt = name + "的涂装大图";
    fullImage.src = img.currentSrc;
    fullPreview.style.setProperty("--image-ratio", img.naturalWidth / img.naturalHeight);
    fullPreview.showModal();
  }, "thumbnail-button", true);
  trigger.setAttribute("aria-label", `查看「${name}」的大图`);
  trigger.setAttribute("aria-haspopup", "dialog");
  if (state.report.phase !== "save" && typeof hoverPreview.showPopover === "function") {
    trigger.addEventListener("pointerenter", event => {
      if (event.pointerType !== "mouse") return;
      hideHoverPreview();
      hoverTimer = setTimeout(() => showHoverPreview(img), 300);
    });
    trigger.addEventListener("pointerleave", hideHoverPreview);
  }
  img.addEventListener("load", () => { trigger.disabled = false; }, {once: true});
  img.addEventListener("error", () => trigger.replaceWith(MaterialUI.thumbnailFailure(img.src, card.target_name + " / bigThumb.webp")), {once: true});
  trigger.append(img);
  img.src = card.thumbnail;
  return trigger;
}

fullPreview.querySelector("button").addEventListener("click", () => fullPreview.close());
fullPreview.addEventListener("click", event => {
  if (event.target === fullPreview) fullPreview.close();
});
fullPreview.addEventListener("close", () => fullImage.removeAttribute("src"));
detailsDialog.querySelector("button").addEventListener("click", () => detailsDialog.close());
for (const event of ["scroll", "resize"]) {
  window.addEventListener(event, () => {
    if (hoverPreview.isConnected) hoverPreview.hidePopover?.();
  }, true);
}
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
  if (title) warning.append(node("strong", title));
  warning.append(...details);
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

function detailsButton(label, name, focusKey, describe, needsReview = false) {
  const trigger = button(label, () => {
    const {fields, issues = [], extra = [], removable} = describe();
    detailsTitle.textContent = name;
    detailsBody.replaceChildren(detailFields(fields), ...extra);
    if (issues.length) {
      const list = node("ul", null, "livery-issues");
      for (const issue of new Set(issues)) list.append(node("li", issue));
      detailsBody.prepend(reviewWarning("需要核对", list));
    }
    detailsActions.replaceChildren(...(removable ? [deleteButton(removable)] : []));
    detailsDialog.showModal();
  }, "ui-action compact details-trigger", state.busy);
  trigger.dataset.reviewFocus = focusKey;
  trigger.setAttribute("aria-haspopup", "dialog");
  trigger.setAttribute("aria-label", `查看「${name}」的${label}${needsReview ? "，有信息需核对" : ""}`);
  if (needsReview) {
    const badge = node("span", "需核对", "ui-badge");
    badge.dataset.tone = "warning";
    trigger.append(badge);
  }
  return trigger;
}

function pathDisclosure(id, label, path) {
  const details = node("details", null, "path-disclosure");
  details.id = id;
  details.open = Boolean(document.getElementById(id)?.open);
  details.append(node("summary", label), node("p", path, "subtle"));
  return details;
}

function identityRows(card) {
  if (card.diagnostics?.same && card.diagnostics.header === "matched" && !card.metadata_error) {
    return [["作者身份", identityValue(card.header_author_identity)]];
  }
  return [["header 身份字段", identityValue(card.header_author_identity)],
    ["C_livery 身份字段", identityValue(card.body_author_identity)]];
}

function duplicateStatus(comparisons, item) {
  if (item?.sources?.length > 1) return "解包查重时合并了 " + item.sources.length + " 份相同涂装";
  if (!comparisons?.length) return "无同车对照";
  if (comparisons.some(c => c.same_files?.length === 3)) return "三份文件完全相同";
  if (comparisons.some(c => c.same_files?.includes("C_livery"))) return "存在相同正文";
  if (comparisons.some(c => c.unavailable_files?.length)) return "部分文件无法核对";
  return "未发现相同正文";
}

function appendPreview(actions, card) {
  if (!card?.preview) return;
  actions.append(MaterialUI.previewButton(card.preview, card.name || card.target_name, state.report.preview_url));
}

function showCard(card, {title, source, model, tools = [], actions = [], fields = [], removable, comparisons}) {
  const element = node("article", null, "card compare-card ui-panel no-margin");
  const toolbar = node("div", null, "card-toolbar");
  toolbar.append(node("h3", title), ...tools);
  if (state.report.phase === "batch") appendPreview(toolbar, card);
  const media = node("div", null, "review-media");
  const image = imageFor(card);
  if (image.matches("button")) image.dataset.reviewFocus = "image-" + title;
  media.append(image);
  const body = node("div", null, "card-body");
  const name = card.name?.trim() ? card.name : card.target_name;
  const issues = [card.metadata_error, card.vinyl_error, ...MaterialUI.metadataIssues(card)].filter(Boolean);
  const technical = detailsButton("技术详情", name, "details-" + title, () => ({
    fields: [...fields, ["作者", authorValue(card.author)],
      ...identityRows(card), ...MaterialUI.metadataRows(card),
      ["重复核对", duplicateStatus(comparisons ?? removable?.comparisons, removable)],
      ["目录", card.target_name], ["来源", source]],
    issues, removable, extra: [MaterialUI.metadataExtras(card)],
  }), Boolean(issues.length));
  body.append(MaterialUI.liverySummary(card, {name, model, author: authorValue(card.author), heading: "h4"}),
    ...actions, technical);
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

function emptyCandidateText() {
  if (!state.report.candidates.length) return "本批没有候选涂装";
  if (candidateSearch.value.trim() || generationSelect.value) return "无匹配涂装";
  return state.filter === "review" ? "暂无待核对涂装" : "暂无待导入涂装";
}

function renderList(advance) {
  const selector = document.querySelector("#filters");
  const {candidates} = state.report;
  const normalize = value => String(value ?? "").normalize("NFKC").toLocaleLowerCase();
  const terms = normalize(candidateSearch.value).trim().split(/\s+/).filter(Boolean);
  const matches = candidates.filter(item => {
    if (!matchesGeneration(item)) return false;
    if (!terms.length) return true;
    const text = [item.card?.name, item.car_name, item.card?.author, item.id, item.target_name,
      item.card?.target_name, item.carid, formatCarid(item.carid)].map(normalize).join(" ");
    return terms.every(term => text.includes(term));
  });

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
    const index = advance ? candidates.findIndex(item => item.id === state.id) : -1;
    const visible = new Set(items.map(item => item.id));
    const next = index < 0 ? items[0] : candidates.slice(index + 1).find(item => visible.has(item.id))
      ?? candidates.slice(0, index).findLast(item => visible.has(item.id));
    selectCandidate(next?.id ?? null);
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
    element.append(MaterialUI.generationBadge(candidateGeneration(item)));
    candidateList.append(element);
  }
  if (!items.length) candidateList.append(node("p", emptyCandidateText(), "ui-empty"));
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
  const actions = node("div", null, "ui-action-row ui-dialog-actions");
  const cancel = button("取消", () => deleteDialog.close(), "border ui-action");
  cancel.autofocus = true;
  actions.append(cancel, button("删除暂存副本", () => {
    deleteDialog.close();
    if (detailsDialog.open) detailsDialog.close();
    requestReview({candidate_id: item.id, action: "remove"});
  }, "border text-danger ui-action"));
  deleteDialog.replaceChildren(title, description, actions);
  deleteDialog.showModal();
}

function exclusionButton(item) {
  const excluded = item.status === "skipped";
  const action = button(excluded ? resetReviewLabel : "不导入", () => requestReview({
    candidate_id: item.id, action: excluded ? "reset" : "skip",
  }), "border ui-action compact", state.busy);
  action.dataset.reviewFocus = "exclude-" + item.id;
  return action;
}

function comparisonScore(comparison, candidate) {
  const vinyl = comparison.vinyl_similarity;
  const scored = Number.isFinite(vinyl?.score);
  const value = scored ? vinylScore(vinyl.score) : "无法计算";
  const score = node("div", null, "comparison-score");
  const lines = [];
  if (scored) {
    lines.push(`左侧纹饰 ${vinyl.candidate_layers} 层`, `右侧纹饰 ${vinyl.comparison_layers} 层`, `匹配纹饰 ${vinyl.matching} 层`);
  } else {
    lines.push(candidate.vinyl_error || comparison.card.vinyl_error
      ? "纹饰读取失败，请在对应涂装的技术详情中查看原因。" : "两份涂装均无纹饰。");
  }
  if (comparison.same_files.length) {
    lines.push("相同文件 " + comparison.same_files.join("、"));
  }
  if (comparison.unavailable_files.length) {
    lines.push("无法读取的文件 " + comparison.unavailable_files.join("、"));
  }
  if (comparison.same_author) {
    lines.push(comparison.author_identity_differs ? "作者同名，身份字段不同" : "同一作者");
  }
  score.tabIndex = 0;
  score.dataset.reviewFocus = "similarity";
  score.setAttribute("role", "group");
  score.setAttribute("aria-label", "纹饰相似度 " + value);
  score.append(node("h3", "纹饰相似度"),
    node("strong", value, vinyl?.score === 100 ? "full-score" : ""),
    node("small", "（悬停查看详情）", "subtle"));
  return withHelp(score, lines.join("\n"));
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
    pair.append(showCard(item.card, {title, source: sourcesFor(item), model: candidateModel(item), actions: [exclusionButton(item)],
      fields: [["候选编号", item.id]], removable: item}));
  }
  batchDialog.replaceChildren(heading, comparisonScore(comparison, left.card));
  if (comparison.directory_conflict) batchDialog.append(reviewWarning("两份涂装使用同一目标目录",
    node("span", comparison.card.target_name, "review-warning-path")));
  batchDialog.append(pair);
  if (!batchDialog.open) batchDialog.showModal();
  else if (focusKey) restoreReviewFocus(batchDialog, focusKey, close);
}

function galleryCard(item, candidates) {
  const card = node("article", null, "card gallery-card ui-panel no-margin");
  const body = node("div", null, "card-body");
  const directory = item.card?.target_name || item.target_name;
  const name = candidateName(item);
  const selected = state.selection.includes(item.id);
  card.classList.toggle("gallery-card-selected", selected);
  const inactive = ["removed", "imported", "reverted"].includes(item.status);
  const model = candidateModel(item);
  const author = item.card && !["imported", "reverted"].includes(item.status) ? authorValue(item.card.author) : "无法读取";
  body.append(MaterialUI.liverySummary(item.card, {
    name, model, author, heading: "h4", badge: candidateBadge(item), stats: !inactive,
  }));
  if (!item.card) body.append(MaterialUI.generationBadge(candidateGeneration(item)));
  const issues = [item.reason, item.card?.metadata_error, item.card?.vinyl_error,
    ...(item.card && !inactive ? MaterialUI.metadataIssues(item.card) : [])].filter(Boolean);
  const technical = detailsButton("详情", name, "gallery-details-" + item.id, () => {
    const fields = [["候选编号", item.id], ["车型", model], ["作者", typeof author === "string" ? author : author.cloneNode(true)],
      ["目标目录", directory], ["来源", sourcesFor(item)]];
    if (item.car_name) fields.push(["车辆 ID", formatCarid(item.carid)]);
    if (item.card && !inactive) {
      fields.push(...identityRows(item.card), ["重复核对", duplicateStatus(item.comparisons, item)],
        ...MaterialUI.metadataRows(item.card));
    }
    return {fields, issues, removable: inactive ? null : item,
      extra: !inactive && item.card ? [MaterialUI.metadataExtras(item.card)] : []};
  }, Boolean(issues.length && !item.reason));
  if (item.batch_conflicts.length) body.append(node("p", "同名目录冲突", "gallery-alert danger"));
  const actions = node("div", null, "ui-action-row gallery-actions");
  if (!inactive) {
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
  }
  appendPreview(actions, item.card);
  actions.append(technical);
  body.append(actions);
  const media = node("div", null, "review-media");
  const image = item.card && !inactive ? imageFor(item.card) : node("div", "无缩略图", "image-placeholder");
  if (image.matches("button")) image.dataset.reviewFocus = "gallery-image-" + item.id;
  media.append(image);
  card.append(media, body);
  return card;
}

function galleryGrid(ids, candidates) {
  const grid = node("div", null, "gallery-grid");
  for (const id of ids) grid.append(galleryCard(candidates.get(id), candidates));
  return grid;
}

function renderBatch(focus = document.activeElement, returnFocus) {
  hideHoverPreview();
  const {candidates: items, batch_conflicts: conflicts, batch_groups: sections} = state.report;
  const candidates = new Map(items.map(item => [item.id, item]));
  state.selection = state.selection.filter(id => candidates.get(id)?.comparisons.length);
  const previousContent = workspace.querySelector(".batch-content");
  const scroll = previousContent?.scrollTop ?? 0;
  const focusKey = workspace.contains(focus) ? focus.dataset.reviewFocus : null;
  const dialogFocusKey = batchDialog.contains(focus) ? focus.dataset.reviewFocus : null;

  const heading = node("div", null, "workspace-head gallery-heading batch-heading");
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
  heading.append(title, generationControl, selection, phaseActions);

  const content = node("div", null, "batch-content");
  if (!items.length) content.append(node("p", "本批没有候选涂装", "ui-empty"));
  const visible = id => matchesGeneration(candidates.get(id));
  if (generationSelect.value) {
    const count = items.filter(matchesGeneration).length;
    generationControl.after(node("span", "显示 " + count + " 份", "subtle"));
    if (!count) content.append(node("p", "无匹配涂装", "ui-empty"));
  }
  const unresolved = [];
  const resolved = [];
  const similar = [];
  const otherIds = [];
  for (const section of sections) {
    otherIds.push(...section.other.filter(visible));
    for (const ids of section.conflicts) {
      const matches = ids.filter(visible);
      if (!matches.length) continue;
      const target = ids.some(id => candidates.get(id).batch_conflicts.length) ? unresolved : resolved;
      target.push({ids: matches, directory: candidates.get(ids[0]).target_name});
    }
    for (const ids of section.similar) {
      const matches = ids.filter(visible);
      if (matches.length) similar.push({ids: matches});
    }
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
      group.append(galleryGrid(ids, candidates));
      area.append(group);
    }
    content.append(area);
  }
  if (otherIds.length) {
    const area = node("details", null, "gallery-section gallery-other");
    const summary = node("summary", `其他候选（${otherIds.length} 份）`);
    summary.dataset.reviewFocus = "other-candidates";
    area.append(summary);
    area.open = Boolean(generationSelect.value) || state.showOtherCandidates;
    const addCards = () => {
      if (area.open && area.childElementCount === 1) area.append(galleryGrid(otherIds, candidates));
    };
    area.addEventListener("toggle", () => {
      if (!area.isConnected) return;
      if (!generationSelect.value) state.showOtherCandidates = area.open;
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
  const pair = node("div", null, "compare-grid");
  pair.append(showCard(item.card, {title: "新涂装", model: candidateModel(item), source: sourcesFor(item), removable: item,
    fields: [["候选编号", item.id], ["车辆 ID", formatCarid(item.carid)]]}));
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

  const score = node("div", null, "save-score");
  pair.before(score);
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
    if (card.unavailable_files.length) markArea.append(node("p", "部分文件无法读取，无法标记待删除。", "subtle danger"));
    else if (!controls.blocked) markArea.append(node("p", "加入待导入时保存标记。", "subtle"));
    const savedCard = showCard(card, {title: "已有涂装", model: candidateModel(item), source: state.report.save_path + "\\" + name,
      comparisons: [selected], tools: [sourceControl, mark], actions: markArea.childElementCount ? [markArea] : []});
    if (pair.children.length === 2) pair.lastElementChild.replaceWith(savedCard);
    else pair.append(savedCard);
    score.replaceChildren(comparisonScore(selected, item.card));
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
      node("span", state.report.save_path + "\\" + item.save_conflict, "review-warning-path")));
  }
  if (item.batch_conflicts.length) {
    content.append(reviewWarning("批次目标目录冲突", node("p", "请返回同批审核处理。同名涂装最多保留一份。"),
      node("span", item.target_name, "review-warning-path"), errorDetails("冲突候选", item.batch_conflicts.join("、"))));
  }
  if (item.status === "invalid_stage") {
    const warning = reviewWarning(labels[item.status], node("p", "暂存文件缺失或已变化，无法加入待导入。"));
    if (item.reason) warning.append(errorDetails("查看暂存文件异常详情", item.reason));
    content.append(warning);
  } else if (item.reason) {
    content.append(errorDetails(labels[item.status], item.reason));
  }
  const hasDecision = Boolean(item.action);
  const requiresOldChoice = Boolean(item.old_version_error);
  const mark = state.oldDraft || (requiresOldChoice ? null : state.report.decisions[item.id]);
  const controls = {
    oldDirectory: mark?.old_directory ?? null, oldSha256: mark?.old_sha256 ?? null, requiresOldChoice,
    summary: node("div", null, "decision-summary"),
    blocked: state.busy || hasDecision || Boolean(item.save_conflict || item.batch_conflicts.length)
      || item.status === "invalid_stage",
  };
  if (requiresOldChoice) content.append(reviewWarning("旧版涂装校验失败", node("p", item.old_version_error)));
  controls.approve = button("加入待导入", () => requestReview({
    candidate_id: item.id, action: "approve", old_directory: controls.oldDirectory ?? null,
    old_sha256: controls.oldSha256,
  }), "primary ui-action", controls.blocked || (requiresOldChoice && !controls.oldDirectory));
  controls.approve.dataset.reviewFocus = "approve";
  controls.summary.setAttribute("aria-live", "polite");
  const decisions = node("div", null, "ui-action-row");
  if (hasDecision) {
    const reset = button(resetReviewLabel,
      () => requestReview({candidate_id: item.id, action: "reset"}),
      "border ui-action compact", state.busy);
    reset.dataset.reviewFocus = "reset";
    if (requiresOldChoice) withHelp(reset, "重置后会清除待删除标记。");
    decisions.append(reset);
  }
  const skip = button("不导入", () => requestReview({candidate_id: item.id, action: "skip"}),
    "border ui-action compact", state.busy || hasDecision);
  skip.dataset.reviewFocus = "exclude-" + item.id;
  decisions.append(skip, controls.approve);
  actions.append(controls.summary, decisions);
  if (item.card) renderSaveComparison(item, controls, content);
  else {
    content.append(detailsButton("技术详情", candidateName(item), "details-candidate", () => ({
      fields: [["候选编号", item.id], ["目标目录", item.target_name], ["来源", sourcesFor(item)]], removable: item,
    })));
  }
}

function renderSave(focus = document.activeElement, previousId = state.id, advance = false) {
  const listScroll = candidateList.scrollTop;
  const previousContent = workspace.querySelector(".save-detail");
  const detailScroll = previousContent?.scrollTop ?? 0;
  const focusKey = review.contains(focus) && focus !== candidateSearch ? focus.dataset.reviewFocus : null;
  const items = renderList(advance);
  const index = items.findIndex(item => item.id === state.id);
  const content = node("div", null, "save-detail");
  const actionBar = node("div", null, "review-decision-bar");
  if (index < 0) {
    const hasCandidates = state.report.candidates.length > 0;
    const empty = node("div", null, "ui-empty save-empty");
    empty.append(node("h2", emptyCandidateText()));
    if (hasCandidates && state.filter === "review" && !candidateSearch.value.trim() && !generationSelect.value) {
      const next = button(openMetadata.textContent, () => openMetadata.click(),
        "primary ui-action compact", openMetadata.disabled);
      next.setAttribute("aria-describedby", "metadata-gate");
      empty.append(next);
    } else if (hasCandidates) empty.append(button("返回", () => {
      candidateSearch.value = "";
      generationSelect.value = "";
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
  if (previousId === state.id) content.scrollTop = detailScroll;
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
  const section = node("section", null, "author-snapshot no-margin");
  section.append(node("h4", title), detailFields([
    ["作者", authorValue(author.name)],
    ["header 身份字段", identityValue(author.identity)],
    ["C_livery 身份字段", identityValue(author.body_identity)],
  ]));
  return section;
}

function showAuthorDialog(item, restore = false) {
  const header = node("div", null, "comparison-head");
  const heading = node("h2", restore ? "还原原始作者" : item ? "修改作者" : "存档作者");
  heading.id = "author-dialog-title";
  const close = button(item ? "取消" : "关闭", () => authorDialog.close(), "border ui-action");
  close.autofocus = true;
  header.append(heading);
  authorDialog.replaceChildren(header);
  if (!item) {
    header.append(close);
    authorDialog.append(...MaterialUI.authorTable(state.report.metadata.authors));
    authorDialog.showModal();
    return;
  }
  authorDialog.append(node("p", candidateName(item), "author-subject"), node("p", "修改将保存到暂存涂装。", "subtle"));

  const current = {
    name: item.card.author, identity: item.card.header_author_identity, body_identity: item.card.body_author_identity,
  };
  const diff = node("div", null, "author-diff");
  let selected = restore ? item.author_edit.before : null;
  let request;
  const confirm = button(restore ? "确认还原作者" : "确认修改作者", () => {
    if (!selected) return;
    let authorFields = {};
    if (!restore) {
      authorFields = {scope: request.scope, author_name: request.name,
        author_identity: request.identity, manual_identity: request.manual_identity};
    }
    authorDialog.close();
    requestReview({
      action: restore ? "restore_author" : "edit_author",
      candidate_id: item.id, header_sha256: item.card.sha256.header,
      body_sha256: item.card.sha256.C_livery, confirmed: true,
      ...authorFields,
    });
  }, "primary ui-action", !restore);
  const showDifference = () => {
    diff.replaceChildren(authorSnapshot("当前作者", current));
    if (selected) diff.append(authorSnapshot(restore ? "还原后" : "修改后", selected));
    confirm.disabled = !selected || (current.name === selected.name && current.identity === selected.identity
      && current.body_identity === selected.body_identity);
  };
  if (!restore) {
    authorDialog.append(MaterialUI.authorEditor(state.report.metadata.authors, current, change => {
      request = change;
      selected = null;
      if (change) {
        const id = change.manual_identity ?? change.identity;
        selected = change.scope === "name" ? {...current, name: change.name}
          : {name: change.scope === "both" ? change.name : current.name, identity: id, body_identity: id};
      }
      showDifference();
    }));
  }
  showDifference();
  const actions = node("div", null, "ui-action-row ui-dialog-actions");
  actions.append(close, confirm);
  authorDialog.append(diff, actions);
  authorDialog.showModal();
}

function showAuthorFailures(failures) {
  const heading = node("h2", "存档作者读取失败");
  heading.id = "author-failures-title";
  const close = button("关闭", () => authorFailuresDialog.close(), "border ui-action");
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
  if (isBlankAuthor(card.author)) return "作者显示名为空";
  if (!preview.author_in_save) return "存档未收录该作者";
  if (card.header_author_identity == null) return "header 身份字段无法读取";
  return preview.author_identity_differs ? "存档中同名作者的身份字段不同" : "与存档中的作者身份一致";
}

function renderMetadata() {
  const {items, authors, scan_failures: failures = []} = state.report.metadata;
  const candidates = new Map(state.report.candidates.map(item => [item.id, item]));
  const heading = node("div", null, "workspace-head gallery-heading");
  const summary = node("div");
  summary.append(node("h2", "元数据预览"), node("p", `${items.length} 份待导入涂装`, "subtle"));
  const actions = node("div", null, "ui-action-row");
  actions.append(button(`查看存档作者 (${authors.length})`, () => showAuthorDialog(), "border ui-action", state.busy));
  if (failures.length) {
    actions.append(button(`作者读取失败（${failures.length}）`, () => showAuthorFailures(failures), "border text-danger ui-action", state.busy));
  }
  heading.append(summary, generationControl, actions);
  workspace.replaceChildren(heading);
  if (!items.length) {
    workspace.append(node("p", "暂无待导入涂装", "ui-empty"));
    return;
  }
  workspace.append(node("p", "作者修改保存在暂存涂装中。确认写入时使用预览中的信息。", "subtle"));
  const grid = node("div", null, "gallery-grid metadata-grid");
  for (const preview of items) {
    const item = candidates.get(preview.id);
    if (!matchesGeneration(item)) continue;
    const {card, author_edit: edit} = item;
    const entry = node("article", null, "card ui-panel metadata-card no-margin");
    const media = node("div", null, "review-media");
    media.append(imageFor(card));
    const body = node("div", null, "card-body");
    const authorStatus = node("span", "作者已修改", "ui-badge");
    authorStatus.dataset.tone = "active";
    body.append(MaterialUI.liverySummary(card, {
      name: candidateName(item), model: preview.car_name || candidateModel(item), author: authorValue(card.author),
      heading: "h3", badge: edit ? authorStatus : null,
    }));
    const warnings = MaterialUI.metadataIssues(card);
    if (card.metadata_error) warnings.push(card.metadata_error);
    if (preview.header_carid == null && !card.metadata_error) warnings.push("header 未包含车型编号。");
    if (preview.header_carid != null && Number(preview.directory_carid) !== preview.header_carid) {
      warnings.push("目录与 header 的 carid 不一致。");
    }
    if (card.vinyl_error) warnings.push(card.vinyl_error);
    const authorIssue = card.author == null || isBlankAuthor(card.author) || preview.author_identity_differs;
    const authorCheck = authorCheckResult(card, preview);
    if (authorIssue && !warnings.includes(authorCheck)) warnings.push(authorCheck);
    const technical = detailsButton("技术详情", candidateName(item), "metadata-details-" + item.id, () => {
      const fields = [["车型", preview.car_name || candidateModel(item)], ["作者", authorValue(card.author)],
        ["来源", sourcesFor(item)], ["目录", item.target_name], ["目录车辆 ID", formatCarid(preview.directory_carid)],
        ["header 车辆 ID", formatCarid(preview.header_carid)], ...identityRows(card),
        ["重复核对", duplicateStatus(item.comparisons, item)], ...MaterialUI.metadataRows(card)];
      if (!authorIssue) fields.push(["核对结果", authorCheck]);
      const extra = [MaterialUI.metadataExtras(card)];
      if (edit) {
        const diff = node("div", null, "author-diff");
        diff.append(authorSnapshot("修改前", edit.before), authorSnapshot("修改后", edit.after));
        extra.push(diff);
      }
      return {fields, issues: warnings, extra};
    }, Boolean(warnings.length));
    const actions = node("div", null, "ui-action-row metadata-actions");
    const modify = button("修改作者", () => showAuthorDialog(item), "tonal ui-action compact",
      state.busy || Boolean(card.metadata_error) || card.header_kind !== 3 || card.body_author_identity == null);
    modify.dataset.reviewFocus = "author-edit-" + item.id;
    actions.append(modify);
    appendPreview(actions, card);
    if (edit) {
      const restore = button("还原原始作者", () => showAuthorDialog(item, true), "border ui-action compact", state.busy);
      restore.dataset.reviewFocus = "author-restore-" + item.id;
      actions.append(restore);
    }
    actions.append(technical);
    body.append(actions);
    entry.append(media, body);
    grid.append(entry);
  }
  if (generationSelect.value) generationControl.after(node("span", "显示 " + grid.childElementCount + " 份，筛选不影响导入清单。", "subtle"));
  workspace.append(grid.childElementCount ? grid : node("p", "无匹配涂装", "ui-empty"));
}

function renderGameLocations(locations) {
  const section = node("section", null, "game-locations");
  const heading = node("h2", "游戏内位置");
  heading.id = "game-locations-title";
  section.setAttribute("aria-labelledby", heading.id);
  section.append(heading);
  const controls = node("div", null, "ui-action-row location-controls");
  controls.append(button("刷新位置", () => refreshLocations(true), "border ui-action compact", state.busy || locationsLoading));
  if (state.locationSession) {
    controls.append(withHelp(button("结束定位并标记", () => requestReview({action: "locate", method: "complete",
      session: state.locationSession}), "border ui-action compact", state.busy), "也可在游戏内按 F3 结束当前目标的定位。"));
  }
  section.append(controls);
  if (locations.error) {
    section.append(errorNotice("游戏内位置计算失败", locations.error));
    return section;
  }

  section.append(node("p", locations.game_running
    ? "在游戏的「我的设计」首页把指针移到第 1 列上排，再点击目标卡片的「定位」。"
    : "请先启动 FH6 并进入「我的设计」首页，再点击目标卡片的「定位」。", "subtle"));
  if (locations.simulated_navigation) {
    const timing = detailFields([["按住时长", `${locations.key_hold_ms} ms`], ["按键间隔", `${locations.key_gap_ms} ms`]]);
    timing.className = "save-facts";
    section.append(timing);
  } else {
    const keys = node("ul", null, "location-shortcuts");
    keys.setAttribute("aria-label", "游戏内快捷键");
    for (const [key, action] of [["F1", "确认已到末列"], ["F2", "重新定位"], ["F3", "完成定位"]]) {
      const item = node("li");
      item.append(node("kbd", key), node("span", action));
      keys.append(item);
    }
    section.append(keys);
  }
  if (locations.old_versions.some(item => item.position)) {
    section.append(node("p", "可在游戏中手动删除旧版。删除后把指针移回第 1 列上排，并确认位置已更新。", "subtle"));
  }
  const status = node("div", null, "location-status");
  if (state.locationNotice?.error) status.append(errorNotice("自动定位失败", state.locationNotice.error));
  else status.textContent = state.locationNotice?.text || "";
  status.id = "location-status";
  status.setAttribute("role", "status");
  section.append(status);
  if (!locations.simulated_navigation && !locations.calibration_ready && state.report.navigator_url) {
    const link = node("a", "校准定位器", "button border ui-action compact");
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
      const title = node("h4", item.name || item.target_name, "location-title");
      const author = node("p", item.author?.trim() || "作者未知", "location-author");
      const date = item.game_date
        ? node("time", item.game_date.replaceAll("-", "/"), "location-date")
        : node("p", "日期未知", "location-date subtle");
      if (item.game_date) date.dateTime = item.game_date;
      preview.append(title, author, imageFor(item), date);
      const body = node("div", null, "card-body");
      const {position} = item;
      const label = position
        ? `第 ${position.column} 列${position.row === 1 ? "上排" : "下排"}`
        : "当前位置不可用";
      const fields = [
        ["车型", item.car_name || "未找到车型名称"],
        ["目录", item.target_name],
        ["位置", label],
      ];
      const completed = locations.completed?.[item.completion_key];
      if (position) fields.push(["存档总列数", String(locations.total_columns)]);
      if (position && !item.error && locations.simulated_navigation) {
        const keys = item.key_path.map(([key, count]) => `${key}×${count}`).join(" ");
        fields.push(["最短按键路线", keys || "就在起点，无需按键"]);
      }
      body.append(detailFields(fields));
      if (position && !item.error) {
        const method = locations.simulated_navigation ? "keys" : "wheel";
        const locate = () => requestReview({action: "locate", method, kind, candidate_id: item.candidate_id,
          target_name: item.target_name, ...position, total_columns: locations.total_columns});
        const actions = node("div", null, "ui-action-row location-controls");
        actions.append(withHelp(button("定位", locate, (completed ? "tonal" : "primary") + " ui-action compact", state.busy),
          locations.simulated_navigation ? "从「我的设计」首页开始，程序会发送方向键移动到目标涂装。"
            : "从「我的设计」首页开始，切回游戏后按右上角浮窗操作。"));
        appendPreview(actions, item);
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
    state.locationNotice = {error};
  } finally {
    locationsLoading = false;
  }
  hideHoverPreview();
  document.querySelector(".game-locations")?.replaceWith(renderGameLocations(report.game_locations));
}

const changeLabels = {added: "新增", removed: "移除", modified: "修改"};

function showFileChanges(title, target, changes, labels = changeLabels, emptyMessage = "没有文件变更。") {
  const heading = node("h2", title);
  heading.id = "file-changes-title";
  const header = node("div", null, "comparison-head");
  const close = button("关闭", () => fileChangesDialog.close(), "border ui-action");
  close.autofocus = true;
  header.append(heading, close);
  const facts = detailFields([["存档位置", target]]);
  facts.className = "save-facts";
  fileChangesDialog.replaceChildren(header, facts,
    node("p", changes.length ? `共 ${changes.length} 项` : emptyMessage));
  if (changes.length) {
    const list = node("ul", null, "restore-changes");
    for (const {path, change} of changes) {
      const item = node("li");
      item.append(node("span", labels[change], "ui-badge"), node("span", path));
      list.append(item);
    }
    fileChangesDialog.append(list);
  }
  fileChangesDialog.showModal();
}

function changesButton(title, target, changes, labels) {
  const trigger = button(`${title}（${changes.length} 项）`, () => showFileChanges(title, target, changes, labels), "border ui-action compact");
  trigger.setAttribute("aria-haspopup", "dialog");
  return trigger;
}

function showImportConfirmation(queue, saveRoot, token) {
  const heading = node("h2", "确认写入存档");
  heading.id = "import-dialog-title";
  const description = node("p", `将 ${queue.length} 份涂装写入以下存档。`);
  description.id = "import-dialog-description";
  const actions = node("div", null, "ui-action-row ui-dialog-actions");
  const cancel = button("取消", () => importDialog.close(), "border ui-action");
  cancel.autofocus = true;
  actions.append(cancel, button("确认写入", () => {
    importDialog.close();
    requestReview({action: "commit_import", confirmed: true, plan_token: token});
  }, "primary ui-action"));
  const changes = queue.flatMap(item => Object.keys(item.sha256).sort().map(name =>
    ({path: item.target_name + "/" + name, change: "added"})));
  const facts = detailFields([["写入位置", saveRoot]]);
  facts.className = "save-facts";
  importDialog.replaceChildren(heading, description, facts, node("p", "请关闭 FH6 并等待存档同步完成。"),
    changesButton("查看将写入的文件", saveRoot, changes), actions);
  importDialog.showModal();
}

function renderImport() {
  const {pending_import: queue, candidates, save_root} = state.report;
  const {entries, backup_manifest: manifest, backup_exists: backedUp, legacy_backup: legacyBackup,
    account_root: account, blocked, plan_token: token, restore} = state.report.import;
  const page = node("div", null, "import-workspace");
  page.append(node("h2", state.report.history_only ? "导入记录与恢复" : "导入与恢复", "review-page-title"));
  const byId = new Map(candidates.map(item => [item.id, item]));
  if (!state.report.history_only) {
    const pending = node("section", null, "import-section");
    const heading = node("div", null, "workspace-head");
    const title = node("div");
    title.append(node("h3", "待导入涂装"), node("p", `${queue.length} 份`, "subtle"));
    heading.append(title);
    if (queue.length) {
      const write = button("确认写入存档", () => showImportConfirmation(queue, save_root, token),
        "primary ui-action", state.busy || Boolean(blocked));
      write.dataset.reviewFocus = "write-review";
      write.setAttribute("aria-describedby", blocked ? "write-conditions write-blocker" : "write-conditions");
      heading.append(write);
    }
    const facts = detailFields([["写入位置", save_root]]);
    facts.className = "save-facts";
    pending.append(heading, facts);
    if (queue.length) {
      const conditions = node("p", "请关闭 FH6 并等待存档同步完成。", "subtle");
      conditions.id = "write-conditions";
      pending.append(conditions);
    }
    if (blocked) {
      const blocker = reviewWarning(null, errorNotice("无法写入存档", blocked));
      blocker.id = "write-blocker";
      pending.append(blocker);
    }
    if (queue.length) pending.append(renderImportList(queue.map(item => [byId.get(item.id) || item]), "待导入清单", blocked));
    else pending.append(node("p", "暂无待导入涂装", "ui-empty"));
    page.append(pending);
  }

  const records = node("section", null, "import-section");
  records.id = "import-records";
  const completed = entries.filter(entry => entry.status === "committed").length;
  records.append(node("h3", "导入记录"));
  if (entries.length) {
    records.append(node("p", `${entries.length} 条记录，${completed} 份已导入`, "subtle"));
    const rows = entries.map(entry => [byId.get(entry.id), entry]).filter(([item]) => item);
    if (rows.length) records.append(renderImportList(rows, "导入记录", blocked));
  } else records.append(node("p", "暂无导入记录", "ui-empty"));
  page.append(records);

  const backups = node("section", null, "import-section backup-section");
  backups.id = "restore-actions";
  backups.append(node("h3", "备份与恢复"));
  const facts = detailFields([["恢复范围", account]]);
  facts.className = "save-facts";
  backups.append(facts);
  if (manifest) {
    const backupLabel = legacyBackup ? "首次全量备份" : "本批全量备份";
    backups.append(pathDisclosure("batch-backup-path", backupLabel, manifest));
    if (!backedUp) backups.append(reviewWarning("找不到全量备份", node("p", manifest)));
  } else if (queue.length) {
    backups.append(node("p", "首次写入前将创建全量备份。", "subtle"));
  } else backups.append(node("p", "暂无全量备份记录", "subtle"));
    if (restore.blocked) backups.append(reviewWarning(null, errorNotice("恢复操作暂停", restore.blocked)));
  const backupActions = node("div", null, "ui-action-row");
  if (restore.pending) {
    const disabled = state.busy || Boolean(restore.blocked);
    backups.append(reviewWarning("恢复尚未完成", node("p", "可以继续恢复，或撤回并保留恢复前的存档。")));
    const resume = button("继续恢复", () => requestReview({action: "resume_restore", confirmed: true}), "tonal ui-action", disabled);
    const cancel = button("撤回未完成的恢复", confirmCancelRestore, "border text-danger ui-action", disabled);
    resume.dataset.reviewFocus = "resume-restore";
    cancel.dataset.reviewFocus = "cancel-restore";
    backupActions.append(resume, cancel);
  } else if (backedUp) {
    const diff = button("查看存档与备份的差异", () => requestReview({action: "preview_restore", restore_kind: "compare"}),
      "border ui-action", state.busy);
    const full = button("恢复全量备份", () => previewRestore("full"), "border text-danger ui-action", state.busy || Boolean(restore.blocked));
    diff.dataset.reviewFocus = "backup-diff";
    full.dataset.reviewFocus = "restore-full";
    backupActions.append(diff, full);
  }
  if (backupActions.childElementCount) backups.append(backupActions);
  if (restore.last) backups.append(pathDisclosure("last-restore-path", "最近一次恢复移出的原目录", restore.last.archive));
  if (restore.last?.changes) backups.append(changesButton("查看最近一次恢复的文件变更",
    restore.last.target, restore.last.changes));
  page.append(backups);
  if (state.report.game_locations) page.append(renderGameLocations(state.report.game_locations));
  workspace.replaceChildren(page);
}

function renderImportList(rows, title, blocked) {
  const savedCards = new Map((state.report.game_locations?.imported || []).map(card => [card.candidate_id, card]));
  const statuses = {committed: "已导入", failed: "写入中断，可重试", copying: "复制中断，可重试",
    ready: "提交中断，可重试", conflict: "存档冲突", reverted: "已撤销新增"};
  const tones = {committed: "success", failed: "error", copying: "warning", ready: "warning", conflict: "error"};
  const columns = ["涂装名称", "状态", "车型", "作者", "目录"];
  const group = node("div", null, "import-list");
  const columnHeadings = node("div", null, "import-columns");
  columnHeadings.setAttribute("aria-hidden", "true");
  columnHeadings.append(...columns.map(title => node("span", title)));
  const list = node("ul", null, "no-margin");
  list.setAttribute("role", "list");
  list.setAttribute("aria-label", title);
  group.append(columnHeadings, list);
  for (const [item, record] of rows) {
    const row = node("li");
    const saved = savedCards.get(item.id);
    const edit = record?.author_edit;
    const recordedAuthor = record?.author_restored ? edit?.before?.name : record?.author ?? edit?.after?.name;
    const targetName = record?.target_name || item.target_name;
    let fileField = targetName;
    if (record?.target_path && ["committed", "reverted"].includes(record.status)) {
      const changes = Object.keys(record.sha256).sort().map(path => ({path, change: "added"}));
      fileField = button(targetName, () => showFileChanges("本条导入时新增的文件", record.target_path, changes), "border ui-action compact");
      fileField.setAttribute("aria-haspopup", "dialog");
    }
    const status = node("span", record ? statuses[record.status] || "状态未知" : "待导入", "ui-badge");
    status.dataset.tone = record ? tones[record.status] || "" : "active";
    const fields = detailFields([
      [columns[0], node("strong", saved?.name || item.card?.name || record?.name || targetName)],
      [columns[1], status],
      [columns[2], candidateModel(item)],
      [columns[3], authorValue(saved?.author ?? item.card?.author ?? recordedAuthor)],
      [columns[4], fileField],
    ]);
    fields.className = "import-columns";
    row.append(fields);
    const actions = node("div", null, "ui-action-row");
    appendPreview(actions, record?.status === "committed" ? saved : item.card);
    if (record?.status === "committed") {
      if (record.author_restored) row.append(node("p", "已还原原始作者", "subtle"));
      const disabled = state.busy || Boolean(blocked);
      const undo = button("撤销新增", () => previewRestore("remove", item.id), "border text-danger ui-action compact", disabled);
      undo.dataset.reviewFocus = "undo-import-" + item.id;
      actions.append(undo);
      if (record.author_edit && !record.author_restored) {
        const restore = button("仅还原作者", () => previewRestore("author", item.id), "border ui-action compact", disabled);
        restore.dataset.reviewFocus = "restore-author-" + item.id;
        actions.append(restore);
      }
    }
    if (actions.childElementCount) row.append(actions);
    if (record?.error) row.append(errorDetails("写入异常", record.error));
    list.append(row);
  }
  return group;
}

function previewRestore(kind, id) {
  requestReview({action: "preview_restore", restore_kind: kind, candidate_id: id});
}

function confirmCancelRestore() {
  const heading = node("h2", "撤回未完成的恢复？");
  heading.id = "restore-dialog-title";
  const actions = node("div", null, "ui-action-row ui-dialog-actions");
  const cancel = button("取消", () => restoreDialog.close(), "border ui-action");
  cancel.autofocus = true;
  actions.append(cancel, button("撤回恢复", () => {
    restoreDialog.close();
    requestReview({action: "cancel_restore", confirmed: true});
  }, "border text-danger ui-action"));
  restoreDialog.replaceChildren(heading, node("p", "将保留恢复前的存档。"), actions);
  restoreDialog.showModal();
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
  const actions = node("div", null, "ui-action-row ui-dialog-actions");
  const cancel = button("取消", () => restoreDialog.close(), "border ui-action");
  cancel.autofocus = true;
  actions.append(cancel);
  const fields = [[preview.action === "full" ? "将替换的目录" : "目标", preview.target]];
  if (preview.backup_created_at) fields.push(["全量备份时间", new Date(preview.backup_created_at).toLocaleString()]);
  if (preview.backup_manifest) fields.push(["全量备份清单", preview.backup_manifest]);
  const facts = detailFields(fields);
  facts.className = "save-facts";
  restoreDialog.replaceChildren(heading, node("p", descriptions[preview.action], "ui-notice"), facts);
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
  actions.append(button("确认" + titles[preview.action], () => {
    restoreDialog.close();
    requestReview({action: "commit_restore", restore_kind: preview.action, candidate_id: preview.candidate_id,
      token: preview.token, confirmed: true});
  }, "border text-danger ui-action", preview.action === "full" && !preview.change_count));
  restoreDialog.append(actions);
  restoreDialog.showModal();
}

function render(focus, advance) {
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
  workspace.setAttribute("aria-busy", String(state.busy));
  workspace.setAttribute("aria-label", phases[phase]);
  saveNavigation.hidden = phase !== "save";
  generationSelect.disabled = state.busy;
  if (phase === "save") document.querySelector("#filters").before(generationControl);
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
  else renderSave(focus, state.id, advance);
}

const historyView = new URLSearchParams(location.search).get("history") === "1";
const homeLink = document.querySelector("#back-to-home");
homeLink.hidden = !/\/review\/[^/]+\/$/.test(location.pathname);
document.querySelector("#back-to-review").hidden = !historyView;

async function requestReview(choice) {
  if (state.busy) return;
  const focus = document.activeElement;
  const workspaceFocusKey = workspace.contains(focus) ? focus.dataset.reviewFocus : null;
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
  delete notice.dataset.tone;
  state.locationNotice = null;
  if (locating) document.querySelector("#location-status")?.replaceChildren("正在准备定位…");
  let failure;
  let presentDialog;
  let advance = false;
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
      presentDialog = () => showFileChanges("当前存档与备份的差异", report.target, report.changes,
        {added: "存档已新增", removed: "存档已缺失", modified: "存档已修改"}, "没有文件变更。");
      return;
    }
    if (previousPhase && previousPhase !== report.phase) {
      generationSelect.value = "";
      state.selection = [];
      if (batchDialog.open) batchDialog.close();
    }
    if (report.phase === "save" && previousPhase !== "save") state.filter = "review";
    state.oldDraft = null;
    state.report = report;
    advance = previousPhase === "save" && report.phase === "save" && state.filter === "review"
      && choice?.candidate_id === state.id && ["approve", "skip", "remove"].includes(choice?.action);
    if (report.import_notice) {
      notice.className = "ui-notice";
      notice.dataset.tone = report.import_notice.error ? "error" : "success";
      if (report.import_notice.error) {
        notice.append(errorNotice("操作未完成", report.import_notice.text));
      } else notice.textContent = report.import_notice.text;
      const details = report.import_notice.file_changes;
      if (details) notice.append(changesButton("查看本次文件变更", details.target, details.changes));
    } else if (report.restore_preview) {
      presentDialog = () => showRestorePreview(report.restore_preview);
    } else if (choice) {
      const messages = {
        approve: "已加入待导入。",
        skip: "已设为不导入。",
        reset: "审核决定已重置。",
        complete_batch: "",
        reopen_batch: "",
        reopen_save: "",
        open_metadata: "",
        open_import: "",
        reopen_metadata: "",
        edit_author: choice.scope === "name" ? "已修改暂存涂装的作者显示名，两处身份保持不变。"
          : "暂存涂装的作者身份已同步并通过校验。",
        restore_author: "暂存 header 和 C_livery 已恢复为原始内容。",
      };
      notice.textContent = messages[choice.action] ?? "审核决定已保存。";
    }
  } catch (error) {
    if (locating) {
      state.locationNotice = {error};
    } else {
      const title = comparing ? "比较存档与备份失败" : choice ? "审核操作失败" : "审核批次读取失败";
      const guidance = !comparing && choice && ["connection", "response"].includes(error.kind)
        ? "请先刷新审核，核对上一次操作的结果。" : undefined;
      failure = errorNotice(title, error, guidance);
      notice.className = "ui-notice";
      notice.dataset.tone = "error";
      notice.replaceChildren(failure);
    }
  } finally {
    state.busy = refresh.disabled = false;
    candidateSearch.disabled = false;
    workspace.setAttribute("aria-busy", "false");
    if (!state.report) workspace.replaceChildren(node("p", "请选择「刷新审核」重试。", "ui-empty"));
    const restoreFocus = document.activeElement === document.body || document.activeElement === focus;
    render(restoreFocus ? focus : document.activeElement, advance);
    if (restoreFocus) {
      const heading = workspace.querySelector("h2");
      if (heading) heading.tabIndex = -1;
      if (previousPhase && state.report?.phase !== previousPhase) heading?.focus({preventScroll: true});
      else if (focus === refresh || focus === candidateSearch) focus.focus({preventScroll: true});
      else if (workspaceFocusKey && ["metadata", "import"].includes(state.report?.phase)) {
        restoreReviewFocus(workspace, workspaceFocusKey, heading);
      }
    }
    presentDialog?.();
    if (failure && batchDialog.open) batchDialog.prepend(failure.cloneNode(true));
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
