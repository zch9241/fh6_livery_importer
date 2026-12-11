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
      count.textContent = matches.length ? matches.length + " 个身份" : "没有匹配的作者身份。";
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

  return {icon, withHelp, authorTable, errorDetails, errorSummary, errorTechnical, errorNotice, request, readJSON,
    thumbnailFailure, refreshAppearance};
})();
