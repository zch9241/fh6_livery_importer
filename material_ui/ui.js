"use strict";

const MaterialUI = (() => {
  let appearanceRequest = 0;
  async function refreshAppearance() {
    const current = ++appearanceRequest;
    try {
      const response = await request("material/appearance", {cache: "no-store"});
      const {mode, color} = await readJSON(response);
      if (current !== appearanceRequest) return;
      document.documentElement.style.colorScheme = mode === "system" ? "light dark" : mode;
      document.body.toggleAttribute("data-accent", Boolean(color));
      if (color) document.body.style.setProperty("--theme-seed", color);
      else document.body.style.removeProperty("--theme-seed");
    } catch {
      // Keep the last applied palette while the local service is unavailable.
    }
  }

  refreshAppearance();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshAppearance();
  });
  setInterval(() => {
    if (!document.hidden) refreshAppearance();
  }, 15000);

  function withHelp(control, description) {
    control.dataset.tooltip = description;
    control.setAttribute("aria-description", description);
    return control;
  }

  for (const control of document.querySelectorAll("[data-tooltip]")) withHelp(control, control.dataset.tooltip);

  const tooltip = document.createElement("div");
  tooltip.className = "material-tooltip";
  tooltip.popover = "manual";
  tooltip.setAttribute("aria-hidden", "true");
  let hover, focus, timer, open;

  function hide() {
    clearTimeout(timer);
    if (open) tooltip.hidePopover();
    open = false;
  }

  function display(control) {
    if (!control?.isConnected || control.closest("[hidden]")) return;
    const bounds = control.getBoundingClientRect();
    if (!bounds.width || !bounds.height) return;
    (control.closest("dialog[open]") || document.body).append(tooltip);
    tooltip.textContent = control.dataset.tooltip;
    tooltip.showPopover();
    open = true;
    const width = tooltip.offsetWidth;
    const height = tooltip.offsetHeight;
    const left = Math.max(8, Math.min(bounds.left, document.documentElement.clientWidth - width - 8));
    const above = bounds.top - height - 6;
    const below = bounds.bottom + 6;
    tooltip.style.left = left + "px";
    tooltip.style.top = (below + height <= window.innerHeight || above < 8 ? below : above) + "px";
  }

  function schedule() {
    hide();
    if (hover) timer = setTimeout(() => display(hover), 350);
    else if (focus) display(focus);
  }

  if (typeof tooltip.showPopover === "function") {
    document.addEventListener("pointerover", event => {
      if (event.pointerType === "touch") return;
      const control = event.target.closest("[data-tooltip]");
      if (!control || hover === control) return;
      hover = control;
      schedule();
    });
    document.addEventListener("pointerout", event => {
      if (!hover?.contains(event.target) || hover.contains(event.relatedTarget)) return;
      hover = null;
      schedule();
    });
    document.addEventListener("focusin", event => {
      focus = event.target.matches(":focus-visible") ? event.target.closest("[data-tooltip]") : null;
      schedule();
    });
    document.addEventListener("focusout", () => {
      focus = null;
      schedule();
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape") hide();
    });
    for (const type of ["click", "scroll", "resize"]) window.addEventListener(type, hide, true);
  }

  function element(tag, value, className) {
    const result = document.createElement(tag);
    if (value != null) result.textContent = value;
    if (className) result.className = className;
    return result;
  }

  function icon(name) {
    const symbol = element("span", name, "ui-icon");
    symbol.setAttribute("aria-hidden", "true");
    return symbol;
  }

  function authorIssues(diagnostics) {
    if (!diagnostics) return [];
    const issues = [];
    if (diagnostics.name_missing) issues.push("作者显示名为空");
    if (diagnostics.same === false) issues.push("header 与 C_livery 的作者身份字段不一致");
    for (const [label, status] of [["header", diagnostics.header], ["C_livery", diagnostics.body]]) {
      if (status === "missing") issues.push(label + " 身份字段为全零");
      if (status === "unreadable") issues.push(label + " 身份字段无法读取");
      if (status === "unexpected") issues.push(label + " 身份前缀异常，未验证账户");
    }
    return issues;
  }

  const surfaces = ["前部", "后部", "车顶", "左侧", "右侧", "尾翼", "前风挡", "后风挡", "顶窗", "左窗", "右窗"];
  const generationLabels = {possible: "可能由程序生成", clear: "未发现明显特征", unknown: "无法分析"};

  function generationFeatures(result) {
    if (result.reason === "mosaic") return result.scattered ? "特征：马赛克拼贴，颜色顺序分散" : "特征：马赛克拼贴";
    if (result.reason === "scattered_order") return "特征：颜色顺序分散";
    return "";
  }

  function generationFilter(id, onChange, value = "") {
    const label = element("label", null, "generation-filter");
    const field = element("span", null, "field border no-margin");
    const select = element("select");
    select.id = id;
    for (const [key, text] of Object.entries({"": "全部涂装", ...generationLabels})) {
      select.add(new Option(text, key));
    }
    select.value = value;
    select.addEventListener("change", () => onChange(select.value));
    field.append(select);
    label.append(element("span", "生成检测（实验性）"), field);
    return label;
  }

  function generationBadge(result) {
    const badge = element("span", null, "livery-generation");
    if (!result || result.status === "clear") return badge;
    const possible = result.status === "possible";
    badge.dataset.status = result.status;
    badge.append(icon(possible ? "grid_view" : "help"), element("span", generationLabels[result.status]));
    return withHelp(badge, possible ? generationFeatures(result) : result.error);
  }

  function previewButton(source, name, url = "preview.html") {
    const button = element("button", null, "border ui-action compact preview-trigger");
    button.type = "button";
    button.setAttribute("aria-haspopup", "dialog");
    button.setAttribute("aria-label", "3D 预览 " + name);
    button.append(icon("view_in_ar"), "3D 预览");
    button.onclick = () => {
      const dialog = element("dialog", null, "ui-dialog livery-preview-dialog");
      const bar = element("div", null, "ui-action-row");
      const close = element("button", "关闭", "ui-action compact");
      close.type = "button";
      close.onclick = () => dialog.close();
      bar.append(element("strong", "3D 涂装预览"), close);
      const frame = element("iframe");
      frame.title = "3D 预览 " + name;
      frame.previewSource = source;
      frame.allowFullscreen = true;
      frame.src = url;
      dialog.setAttribute("aria-label", frame.title);
      dialog.append(bar, frame);
      dialog.onclose = () => {
        dialog.remove();
        button.focus({preventScroll:true});
      };
      document.body.append(dialog);
      dialog.showModal();
    };
    return button;
  }

  function liverySummary(card, {name, model, author, heading = "strong", badge, stats = true}) {
    const container = heading === "strong" ? "span" : "div";
    const summary = element(container, null, "livery-summary");
    const head = element(container, null, "livery-heading");
    const title = element(heading, name, "livery-title");
    title.title = name;
    head.append(title);
    if (badge) head.append(badge);
    summary.append(head);
    function line(symbol, label, value) {
      const row = element("span", null, "livery-line");
      const text = element("span");
      text.append(value);
      text.title = text.textContent;
      row.append(icon(symbol), element("span", label, "ui-sr-only"), text);
      return row;
    }
    if (model) summary.append(line("directions_car", "车型", model));
    const byline = line("person", "作者", author);
    const issues = authorIssues(card?.diagnostics);
    if (issues.length) {
      const warning = icon("warning");
      warning.classList.add("livery-author-warning");
      byline.append(warning, element("span", "作者字段异常", "ui-sr-only"));
      withHelp(byline, issues.join("\n"));
    }
    summary.append(byline);
    if (stats && card) {
      const info = element("span", null, "livery-stats");
      const count = card.body?.stored_layers ?? card.vinyl_layers ?? card.layers;
      info.append(line("calendar_today", "日期", card.game_date || "日期未知"));
      if (!card.pending) info.append(line("layers", "纹饰", count == null ? "无法统计" : count.toLocaleString()));
      summary.append(info, generationBadge(card.generation));
      if (card.other_identical_bodies > 0) {
        summary.append(line("content_copy", "重复涂装", "另有 " + card.other_identical_bodies + " 份相同正文"));
      }
    }
    return summary;
  }

  function generationRows(r) {
    const rows = [["检测结果", generationLabels[r.status]], ["算法版本", r.version], ["解析版本", r.parser_version]];
    if (r.error) rows.push(["原因", r.error]);
    if (r.reason === "no_layers") rows.push(["原因", "没有纹饰"]);
    if (r.eligible != null) rows.push(["参与分析的纹饰", r.eligible]);
    if (r.status === "possible") {
      const ratio = value => (value * 100).toFixed(1) + "%";
      rows.push(["命中特征", generationFeatures(r)], ["投影面", surfaces[r.surface]],
        ["分析范围", r.slot == null ? "面上未分组的纹饰" : "顶层槽位 " + (r.slot + 1)],
        ["范围内有效纹饰", r.count], ["简单图形占比", ratio(r.simple_ratio)],
        ["不同颜色数（含透明度）", r.colors], ["不同颜色数占比", ratio(r.color_ratio)],
        ["连续同色段数", r.runs], ["平均段长", r.mean_run.toFixed(2)], ["归一化步长", r.step.toFixed(4)]);
    }
    return rows;
  }

  function metadataRows(card) {
    const body = card.body || {};
    const rows = [
      ["描述", card.description === "" ? "无描述" : card.description ?? "无法读取"],
      ["记录时间", card.game_time || card.game_date || "未知"],
      ["两文件大小", card.pair_bytes == null ? "未知" : card.pair_bytes.toLocaleString() + " 字节"],
    ];
    if (card.position) {
      const [row, column] = card.position;
      rows.push(["游戏位置", "第 " + column + " 列" + (row === 1 ? "上排" : "下排")]);
    }
    rows.push(["header 纹饰数", card.header_layers], ["分面合计", body.stored_layers ?? "无法读取"],
      ["已解析纹饰", body.tree_layers ?? "无法统计"]);
    return rows.filter(([, value]) => value != null);
  }

  function metadataExtras(card) {
    const body = card.body || {};
    const section = element("div", null, "metadata-extras");
    function group(title, rows, className = "") {
      const block = element("details");
      block.open = className === "section-counts" || className === "generation-evidence";
      const list = element("dl", null, className);
      for (const [key, value] of rows) {
        if (value != null) list.append(element("dt", key), element("dd", value));
      }
      if (!list.childElementCount) return;
      block.append(element("summary", title), list);
      section.append(block);
    }
    if (body.sections) {
      group("各投影面纹饰数", body.sections.map((count, i) => [surfaces[i], count]), "section-counts");
    }
    group("纹饰与车漆", [["分组（不含面根）", body.groups], ["遮罩纹饰", body.masks], ["光栅图形", body.logos],
      ["自定义车漆", body.custom_paint == null ? "未知" : body.custom_paint ? "已启用自定义色" : "未启用自定义色"],
      ["材质记录", body.paint_records], ["面板数", body.panels]]);
    if (card.generation) group("生成检测（实验性）", generationRows(card.generation), "generation-evidence");
    group("格式与资源", [["资源 GUID（原始）", card.asset_id], ["类型编号", card.header_kind],
      ["header 版本", card.header_version], ["正文版本", body.version], ["信息区版本", body.info_version],
      ["来源状态原值", body.source_state], ["类别原值", body.category]]);
    return section;
  }

  function metadataIssues(card) {
    const issues = authorIssues(card.diagnostics);
    const counts = [card.header_layers, card.body?.stored_layers, card.body?.tree_layers].filter(Number.isInteger);
    if (new Set(counts).size > 1) issues.push("纹饰数量不一致，请核对各项计数。");
    for (const error of [card.body?.section_error, card.body?.paint_error, card.body?.tree_error]) {
      if (error) issues.push(error);
    }
    return issues;
  }

  function authorButton(label, help, onClick) {
    const button = element("button", label, "primary ui-action compact");
    button.type = "button";
    button.addEventListener("click", onClick);
    return withHelp(button, help);
  }

  function authorFields(values) {
    const list = element("dl", null, "selection-facts");
    for (const [label, value] of values) {
      if (value != null && value !== "") list.append(element("dt", label), element("dd", value));
    }
    return list;
  }

  function authorValues(title, values) {
    const column = element("section", undefined, "inset author-values no-margin");
    column.append(element("h3", title), authorFields([
      ["作者显示名", values.name === "" ? "（空）" : values.name ?? "无法读取"], ["header 作者身份字段", values.identity],
      ["C_livery 作者身份字段", values.body_identity],
    ]));
    return column;
  }

  function showAuthorChoices(body, detail, {authors, failures}, onPreview) {
    let selected = null;
    const preview = authorButton("预览", "核对将写入的作者显示名、身份字段和全量备份范围", () => {
      if (selected) onPreview(selected);
    });
    preview.disabled = true;
    body.replaceChildren(authorValues("当前作者", {name: detail.author, identity: detail.identity,
      body_identity: detail.body_identity}), authorEditor(authors, {name: detail.author}, author => {
      selected = author;
      preview.disabled = !author;
    }));
    if (failures.length) {
      const skipped = element("details", undefined, "inset");
      const list = element("ul", undefined, "tool-file-list");
      for (const item of failures) list.append(element("li", `${item.path}\n${item.reason}`));
      skipped.append(element("summary", `${failures.length} 个作者来源无法读取`), list);
      body.append(skipped);
    }
    const actions = element("div", undefined, "ui-action-row ui-dialog-actions");
    actions.append(preview);
    body.append(actions);
    body.querySelector("input[name='author-scope']:checked")?.focus();
  }

  function showAuthorPreview(body, plan, undo, model, thumbnail, onConfirm) {
    const compare = element("div", undefined, "tool-compare");
    compare.append(authorValues("当前值", plan.before), authorValues(undo ? "撤销后的值" : "目标值", plan.after));
    const target = element("div", undefined, "tool-preview-target");
    target.append(thumbnail, authorFields([
      ["目标涂装", plan.name || "未命名涂装"], ["车型", model], ["目标目录", plan.target],
      [plan.save_is_copy ? "全量备份范围（ContainersRoot 副本）" : "全量备份范围（整个账号）", plan.backup_scope],
      ["本次全量备份位置", plan.backup_manifest],
    ]));
    body.replaceChildren(target, compare);
    if (plan.no_change) {
      body.append(element("p", "作者信息已一致。", "ui-notice"));
      return;
    }
    const actions = element("div", undefined, "ui-action-row ui-dialog-actions");
    actions.append(authorButton(undo ? "确认撤销" : "确认修改",
      undo ? "校验当前文件并还原上次修改前的作者字段" : "使用本次全量备份，校验当前文件并写入作者字段",
      () => onConfirm()));
    body.append(actions);
  }

  function authorEditor(authors, current, onChange) {
    const editor = element("div", null, "author-editor");
    const choices = element("fieldset", null, "author-scopes");
    choices.append(element("legend", "修改范围"));
    for (const [value, text] of [["both", "显示名和身份字段"], ["name", "仅显示名"], ["identity", "仅身份字段"]]) {
      const radio = element("input");
      radio.type = "radio";
      radio.name = "author-scope";
      radio.value = value;
      radio.checked = value === "both";
      const label = element("label");
      label.append(radio, element("span", text));
      choices.append(label);
    }

    function authorField(id, title) {
      const block = element("div", null, "author-field");
      const label = element("label", title);
      const field = element("div", null, "field border small");
      const input = element("input");
      input.id = label.htmlFor = id;
      input.autocomplete = "off";
      input.spellcheck = false;
      field.append(input);
      const error = element("p", null, "field-error");
      error.id = id + "-error";
      error.setAttribute("aria-live", "polite");
      input.setAttribute("aria-describedby", error.id);
      block.append(label, field, error);
      return {block, input, error};
    }
    const fields = element("div", null, "author-fields");
    const name = authorField("manual-author-name", "作者显示名");
    name.input.value = current.name ?? "";
    name.input.maxLength = 65536;
    name.input.placeholder = "可留空";
    const identity = authorField("manual-author-identity", "身份字段");
    identity.input.placeholder = "16 位十六进制字符";
    fields.append(name.block, identity.block);
    const help = element("p", null, "subtle");
    help.id = "author-scope-help";
    identity.input.setAttribute("aria-describedby", help.id + " " + identity.error.id);
    const warning = element("p", "显示名将留空，无法按作者名匹配这份涂装。", "ui-notice");
    warning.dataset.tone = "warning";
    warning.setAttribute("role", "status");
    warning.id = "author-empty-name";
    const sources = element("details", null, "author-sources");
    const summary = element("summary", "从存档中选择作者");
    let selected = null;
    const scope = () => choices.querySelector(":checked").value;

    function update() {
      const mode = scope();
      name.block.hidden = mode === "identity";
      identity.block.hidden = mode === "name";
      warning.hidden = name.block.hidden || name.input.value !== "";
      name.input.setAttribute("aria-describedby", warning.hidden ? name.error.id : name.error.id + " " + warning.id);
      help.textContent = mode === "name" ? "保留 header 和 C_livery 中各自的身份字段。"
        : "身份字段将同步写入 header 和 C_livery。";
      const display = name.input.value;
      const id = identity.input.value.trim();
      const validId = /^[0-9a-f]{16}$/i.test(id);
      const invalidName = !name.block.hidden && display !== "" &&
        (!/[^\s\p{Cf}]/u.test(display) || /[\p{Cc}\p{Cs}]/u.test(display));
      name.error.textContent = invalidName ? "请填写可见字符，或清空显示名。" : "";
      identity.error.textContent = !identity.block.hidden && id && !validId ? "请输入 16 位字符，仅限 0–9、A–F。" : "";
      for (const field of [name, identity]) field.input.setAttribute("aria-invalid", String(!!field.error.textContent));
      if (invalidName || (mode !== "name" && !validId)) return onChange(null);
      if (mode === "name") return onChange({scope: mode, name: display});
      if (selected && id === selected.identity && (mode === "identity" || display === selected.name)) {
        return onChange({scope: mode, name: selected.name, identity: selected.identity});
      }
      const request = {scope: mode, manual_identity: id.toUpperCase()};
      if (mode === "both") request.name = display;
      onChange(request);
    }

    if (authors.length) {
      sources.append(summary, ...authorTable(authors, author => {
        if (!author) return;
        selected = author;
        if (scope() !== "identity") name.input.value = author.name;
        if (scope() !== "name") identity.input.value = author.identity;
        sources.open = false;
        update();
        (scope() === "identity" ? identity : name).input.focus();
      }));
      sources.querySelector(".author-search").autofocus = false;
    }
    choices.addEventListener("change", update);
    fields.addEventListener("input", () => {
      const checked = sources.querySelector("input:checked");
      if (checked) checked.checked = false;
      update();
    });
    editor.append(choices, fields, help, warning);
    if (authors.length) editor.append(sources);
    update();
    return editor;
  }

  function authorTable(authors, selectAuthor) {
    const field = element("div", null, "field border small author-search-field");
    const search = element("input", null, "author-search");
    search.type = "search";
    search.setAttribute("aria-label", "搜索玩家名字或身份字段");
    search.placeholder = "搜索玩家名字或身份字段";
    search.autofocus = true;
    field.append(search);
    const scroll = element("div", null, "dialog-table-scroll");
    const table = element("table", null, "dialog-table author-table");
    table.setAttribute("aria-label", "存档作者身份");
    const columns = table.createTHead().insertRow();
    for (const title of ["玩家名字", "身份字段", "来源数"]) {
      const column = element("th", title);
      column.scope = "col";
      columns.append(column);
    }
    const rows = table.createTBody();
    scroll.append(table);
    const count = element("p", null, "subtle");
    const populate = () => {
      const query = search.value.trim().toLocaleLowerCase();
      const matches = authors.filter(author =>
        author.name.toLocaleLowerCase().includes(query) || author.identity.toLowerCase().includes(query));
      rows.replaceChildren();
      for (const author of matches) {
        const row = rows.insertRow();
        const player = row.insertCell();
        if (selectAuthor) {
          const radio = element("input");
          radio.type = "radio";
          radio.name = "saved-author";
          radio.setAttribute("aria-label", author.name + " " + author.identity);
          const label = element("label");
          label.append(radio, element("span", author.name));
          player.append(label);
          radio.addEventListener("change", () => selectAuthor(author));
          row.addEventListener("click", event => {
            if (event.target.closest("label")) return;
            radio.focus();
            radio.checked = true;
            selectAuthor(author);
          });
        } else {
          player.textContent = author.name;
        }
        row.insertCell().textContent = author.identity;
        row.insertCell().textContent = author.source_count;
      }
      count.textContent = matches.length ? matches.length + " 位存档作者" : "没有匹配的存档作者。";
    };
    populate();
    search.addEventListener("input", () => {
      populate();
      if (selectAuthor) selectAuthor(null);
    });
    return [field, scroll, count];
  }

  function errorDetails(title, reason) {
    const details = element("details", null, "error-details");
    details.append(element("summary", title), element("div", reason, "error-reason"));
    return details;
  }

  const errorSummaries = [
    [/^请先关闭 FH6，再新建审核批次或写入存档。$/, "FH6 正在运行。请关闭游戏后重试。"],
    [/^存档正在同步，请等待同步目录消失后重试：/, "存档正在同步。请等待同步完成后重试。"],
    [/^未发现有效存档[，。]/, "未找到有效存档。请选择 ContainersRoot 存档目录。"],
    [/^发现多个存档，请用 --save-root 选择：/, "发现多个存档。请选择要使用的存档目录。"],
    [/^请选择 ContainersRoot 存档目录：/, "请选择名为 ContainersRoot 的存档目录。"],
    [/^当前存档版本已切换或暂不可读取，请检查 /, "当前存档版本可能已切换或暂时无法读取。请核对存档目录并刷新。"],
    [/^下载目录不存在：/, "下载目录不存在。请选择一个现有目录。"],
    [/^(暂存位置|备份位置|输出路径)必须是目录：/, "请选择一个目录作为输出位置。"],
    [/^设置中的路径无效：/, "请为设置填写完整的绝对路径，或使用浏览选择。"],
    [/^已采用默认设置，原设置文件已保留：/, "设置文件无法读取，已采用默认设置，原文件已保留。"],
    [/^(下载目录|暂存位置|备份目录|存档范围|账号状态目录)与(下载目录|暂存位置|备份目录|存档范围|账号状态目录)必须是独立目录：/,
      "请选择互不重叠的目录。涉及的路径见技术详情。"],
  ];
  const directErrors = new Set([
    "请输入完整路径，或使用浏览选择。",
    "请选择有效的存档目录。",
    "请选择账号的 current/ContainersRoot，或显式选择使用存档副本。",
    "批次绑定的存档版本已变化。请从下载原件新建批次。",
    "所确认的路径或存档版本已变化，请返回重新核对。",
    "当前存档版本已切换，请以当前存档重新查重和审核后再写入。",
    "当前存档版本已切换，请重新核对存档位置。",
    "当前存档版本已变化，请重新读取并备份存档。",
    "当前存档已变化，请重新读取并备份存档。",
    "存档或版本已变化，请重新进入工具并备份当前存档。",
    "涂装目录或存档版本已变化，请刷新列表。",
    "此定位页面已过期，请重新选择存档。",
    "存档已变化，请刷新位置后重新操作。",
    "涂装在确认后发生变化，请重新预览。",
    "设置已在另一个页面中修改，请重新加载后再保存。",
    "请输入完整的 HTTP 或 HTTPS 车型表地址。",
    "已有后台任务，请等待当前任务完成。",
    "找不到本批关联的全量备份。",
    "存档还有未完成的恢复。",
    "存档还有未完成的恢复，请先继续或撤回恢复。",
    "存档还有未完成的作者修改，请打开「修改存档涂装作者」继续处理。",
  ]);

  function errorSummary(error) {
    if (error?.kind === "connection") return "无法连接本机导入器。请确认启动窗口仍在运行。";
    if (error?.kind === "response") return "无法读取导入器的响应。请确认启动窗口仍在运行。";
    const source = error?.message || String(error);
    if (directErrors.has(source)) return source;
    return errorSummaries.find(([pattern]) => pattern.test(source))?.[1] || "";
  }

  function errorTechnical(error) {
    const details = [error?.message || String(error)];
    if (error?.status) details.push(`HTTP ${error.status}`);
    if (error?.field) details.push(`字段 ${error.field}`);
    if (error?.cause) details.push(String(error.cause));
    return errorDetails("技术详情", details.join("\n"));
  }

  function errorNotice(title, error, guidance) {
    const feedback = element("div", null, "ui-error-feedback");
    const reason = errorSummary(error);
    feedback.append(element("strong", title), element("p", reason || guidance || "请查看技术详情。"));
    if (reason && guidance) feedback.append(element("p", guidance));
    feedback.append(errorTechnical(error));
    return feedback;
  }

  async function request(url, options) {
    try {
      return await fetch(url, options);
    } catch (cause) {
      const error = new Error("浏览器未能连接本机导入器。", {cause});
      error.kind = "connection";
      throw error;
    }
  }

  async function readJSON(response) {
    let data;
    try {
      data = await response.json();
    } catch (cause) {
      const error = new Error("无法读取本机服务响应。", {cause});
      error.kind = "response";
      error.status = response.status;
      throw error;
    }
    if (!response.ok || !data || typeof data !== "object" || Array.isArray(data)) {
      const reason = response.ok ? "响应中缺少预期的数据对象。" : "服务拒绝了请求，未提供进一步说明。";
      const error = new Error(data?.error || `本机服务返回 HTTP ${response.status}。\n${reason}`);
      error.kind = !response.ok && typeof data?.error === "string" ? "server" : "response";
      error.status = response.status;
      error.field = data?.field;
      throw error;
    }
    return data;
  }

  function thumbnailFailure(url, name) {
    const details = errorDetails("缩略图加载失败", name + "\n正在检查图片响应…");
    details.addEventListener("toggle", async () => {
      if (!details.open || details.dataset.checked) return;
      details.dataset.checked = "true";
      let reason;
      try {
        const response = await request(url, {cache: "no-store"});
        if (!response.ok) await readJSON(response);
        const blob = await response.blob();
        if (!blob.size) {
          reason = "缩略图文件为空。";
        } else {
          try {
            const bitmap = await createImageBitmap(blob);
            bitmap.close();
            reason = "重新检查时图片已能正常读取，请刷新页面重新加载。";
          } catch {
            reason = `浏览器无法解码返回的图片（${blob.type || "类型未知"}，${blob.size} 字节），请检查 bigThumb.webp 的文件内容。`;
          }
        }
      } catch (error) {
        reason = [error.message, error.status && `HTTP ${error.status}`, error.cause].filter(Boolean).join("\n");
      }
      details.lastElementChild.textContent = name + "\n" + reason;
    });
    return details;
  }

  return {icon, withHelp, showAuthorChoices, showAuthorPreview, authorTable, authorEditor, authorIssues, metadataRows, metadataExtras, metadataIssues,
    previewButton, liverySummary, generationFilter, generationBadge, generationLabels,
    errorDetails, errorSummary, errorTechnical, errorNotice, request, readJSON,
    thumbnailFailure, refreshAppearance};
})();
