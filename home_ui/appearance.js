"use strict";

const AppearanceSettings = (() => {
  const get = id => document.getElementById(id);
  const form = get("settings-form");
  const panel = get("color-panel");
  const windows = get("windows-accent");
  const custom = get("choose-color");
  const presets = get("preset-colors");
  const channels = ["hue", "saturation", "brightness"];
  let source, color, savedColor, draft, hsv;

  function hexToHSV(hex) {
    const [r, g, b] = hex.slice(1).match(/../g).map(pair => parseInt(pair, 16) / 255);
    const max = Math.max(r, g, b);
    const delta = max - Math.min(r, g, b);
    let sector = 0;
    if (delta) {
      if (max === r) sector = (g - b) / delta;
      else if (max === g) sector = (b - r) / delta + 2;
      else sector = (r - g) / delta + 4;
    }
    return {hue: (sector * 60 + 360) % 360, saturation: max ? 100 * delta / max : 0, brightness: max * 100};
  }

  function hsvToHex({hue, saturation, brightness}) {
    const value = brightness / 100;
    const chroma = value * saturation / 100;
    const sector = (hue % 360) / 60;
    const x = chroma * (1 - Math.abs(sector % 2 - 1));
    const rgb = [[chroma, x, 0], [x, chroma, 0], [0, chroma, x],
                 [0, x, chroma], [x, 0, chroma], [chroma, 0, x]][Math.floor(sector)];
    return "#" + rgb.map(channel => Math.round((channel + value - chroma) * 255).toString(16).padStart(2, "0")).join("");
  }

  function select(nextSource, nextColor) {
    source = nextSource;
    color = nextColor;
    windows.setAttribute("aria-pressed", String(source === "windows"));
    let presetSelected = false;
    for (const button of presets.children) {
      const selected = source === "custom" && button.value === color;
      button.setAttribute("aria-pressed", String(selected));
      presetSelected ||= selected;
    }
    custom.setAttribute("aria-pressed", String(source === "custom" && !presetSelected));
    custom.style.setProperty("--swatch", color);
  }

  function changeColor(nextSource, nextColor) {
    select(nextSource, nextColor);
    form.dispatchEvent(new Event("input", {bubbles: true}));
  }

  for (const [name, hex] of [
    ["蓝色", "#007aff"], ["紫色", "#b82bda"], ["粉色", "#ff2d55"], ["红色", "#ff3b30"],
    ["橙色", "#ff9025"], ["黄色", "#ffcc00"], ["绿色", "#34c759"], ["灰色", "#8e8e93"],
  ]) {
    const button = document.createElement("button");
    button.type = "button";
    button.value = hex;
    button.setAttribute("aria-label", name);
    MaterialUI.withHelp(button, `将${name}设为界面强调色。`);
    button.style.setProperty("--swatch", hex);
    button.addEventListener("click", () => changeColor("custom", hex));
    presets.append(button);
  }
  windows.addEventListener("click", () => changeColor("windows", savedColor));

  function renderDraft() {
    get("color-hex").value = draft.toUpperCase();
    panel.style.setProperty("--sample", draft);
    panel.style.setProperty("--full-brightness", hsvToHex({...hsv, brightness: 100}));
    panel.style.setProperty("--zero-saturation", hsvToHex({...hsv, saturation: 0}));
    panel.style.setProperty("--full-saturation", hsvToHex({...hsv, saturation: 100}));
    for (const channel of channels) {
      const value = Math.round(hsv[channel]) + (channel === "hue" ? "°" : "%");
      get(channel + "-value").textContent = value;
      get("color-" + channel).setAttribute("aria-valuetext", value);
    }
  }

  custom.addEventListener("click", () => {
    draft = color;
    hsv = hexToHSV(color);
    for (const channel of channels) get("color-" + channel).value = Math.round(hsv[channel]);
    renderDraft();
    panel.showModal();
    get("color-hue").focus();
  });
  for (const channel of channels) {
    get("color-" + channel).addEventListener("input", event => {
      hsv[channel] = event.target.valueAsNumber;
      draft = hsvToHex(hsv);
      renderDraft();
    });
  }
  get("cancel-color").addEventListener("click", () => panel.close());
  get("confirm-color").addEventListener("click", () => {
    changeColor("custom", draft);
    panel.close();
  });

  return {
    load(values) {
      savedColor = values.theme_color;
      form.elements.theme_mode.value = values.theme_mode;
      select(values.theme_source, values.theme_color);
    },
    values() {
      return {theme_mode: form.elements.theme_mode.value, theme_source: source, theme_color: color};
    },
  };
})();
