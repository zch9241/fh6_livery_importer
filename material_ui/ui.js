"use strict";

const MaterialUI = (() => {
  const local = document.getElementById("beer-styles");

  function upgradeStyles() {
    const online = document.createElement("link");
    online.rel = "stylesheet";
    online.media = "not all";
    online.href = "https://cdn.jsdelivr.net/npm/beercss@5.0.3/dist/cdn/beer.min.css";
    online.integrity = "sha384-EqZ6IXmk+4jeYN6dm7SEK3B8T8AMiHLEujTTup/LU1rSEjt1Ce8Vz8uI6NQ8czHg";
    online.crossOrigin = "anonymous";
    const timeout = setTimeout(() => online.remove(), 2500);
    online.addEventListener("error", () => {
      clearTimeout(timeout);
      online.remove();
    }, {once: true});
    online.addEventListener("load", () => {
      if (!online.isConnected) return;
      clearTimeout(timeout);
      online.media = "all";
      local.remove();
    }, {once: true});
    local.after(online);
  }

  if (local && navigator.onLine) window.addEventListener("load", upgradeStyles, {once: true});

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

  async function request(url, options) {
    try {
      return await fetch(url, options);
    } catch (cause) {
      throw new TypeError("浏览器未能连接本机导入器。请确认启动窗口仍在运行。\n" + cause.message);
    }
  }

  async function readJSON(response) {
    let data;
    try {
      data = await response.json();
    } catch {
      throw new Error(`本机服务返回的内容无法解析为 JSON（HTTP ${response.status}）。请刷新页面；若会话已结束，请从首页重新打开批次。`);
    }
    if (!response.ok || !data || typeof data !== "object" || Array.isArray(data)) {
      const reason = response.ok ? "响应中缺少预期的数据对象。" : "服务拒绝了请求，未提供进一步说明。";
      const error = new Error(data?.error || `本机服务返回 HTTP ${response.status}。\n${reason}`);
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
        reason = error.message;
      }
      details.lastElementChild.textContent = name + "\n" + reason;
    });
    return details;
  }

  return {icon, withHelp, authorTable, errorDetails, request, readJSON, thumbnailFailure, refreshAppearance};
})();
