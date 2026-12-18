import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { assertSanitized, escapeHtml, sanitizeText } from "./sanitize.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const ICONS_DIR = path.join(REPO_ROOT, "herdr", "mods", "team", "icons");
const DEFAULT_OUT_DIR = path.join(REPO_ROOT, "docs", "images");

export const GRAPHITE_THEME = {
  canvas: "#111214",
  chrome: "#15171a",
  surface: "#1c1f24",
  background: "#131519",
  raised: "#22262c",
  hover: "#272c34",
  selected: "#232d3b",
  popover: "#181b20",
  border: "#2a2f38",
  input: "#353c48",
  foreground: "#e6eaf0",
  muted: "#9aa3b2",
  dim: "#6c7586",
  accent: "#5b9cf6",
  solid: "#e6eaf0",
  solid_foreground: "#111214",
  working: "#e5a54b",
  blocked: "#e05d5d",
  done: "#4ec97b",
  idle: "#6c7586",
  ansi1: "#e05d5d",
  ansi2: "#4ec97b",
  ansi3: "#e5a54b",
  ansi4: "#5b9cf6",
  ansi5: "#b07df0",
  ansi6: "#4ec9c9",
};

function loadIcons() {
  const map = {};
  for (const fname of fs.readdirSync(ICONS_DIR)) {
    if (!fname.endsWith(".svg")) continue;
    map[`mods/team/icons/${fname}`] = fs.readFileSync(path.join(ICONS_DIR, fname), "utf8");
  }
  return map;
}

const ICONS = loadIcons();

function renderMarkdownText(rawText) {
  const escaped = escapeHtml(sanitizeText(rawText));
  return escaped
    .replace(/`([^`\n]+)`/g, `<code style="background:${GRAPHITE_THEME.surface};padding:1px 4px;border-radius:3px;font-family:'SF Mono',Menlo,Monaco,monospace;font-size:0.92em;">$1</code>`)
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\r?\n/g, "<br />");
}

function renderSvgHtml(node, id) {
  const iconPath = node._props?.path || "";
  const rawSvg = ICONS[iconPath] || "";
  let size = 14;
  let color = "";
  let flexNone = false;
  for (const [m, args] of node._calls) {
    if (m === "size") size = args[0];
    else if (m === "text_color") color = args[0];
    else if (m === "flex_none") flexNone = true;
  }
  const styleParts = [
    `width:${size}px`,
    `height:${size}px`,
    "display:inline-flex",
    "align-items:center",
    "justify-content:center",
  ];
  if (flexNone) styleParts.push("flex:none");
  if (color) styleParts.push(`color:${color}`);
  const sizedSvg = rawSvg
    .replace(/width="[^"]*"/, `width="${size}"`)
    .replace(/height="[^"]*"/, `height="${size}"`);
  return `<span${id ? ` id="${escapeHtml(id)}"` : ""} style="${styleParts.join(";")}">${sizedSvg}</span>`;
}

function renderTextViewHtml(node, id) {
  const rawText = String(node._props?.text ?? "");
  const tvStyle = [
    "line-height:1.45",
    "overflow-wrap:break-word",
    "word-break:break-word",
  ];
  let fontSize = 11.5;
  let color = GRAPHITE_THEME.foreground;
  for (const [m, args] of node._calls) {
    if (m === "w_full") tvStyle.push("width:100%");
    else if (m === "flex_1") tvStyle.push("flex:1 1 0%");
    else if (m === "min_w") tvStyle.push(`min-width:${args[0]}px`);
    else if (m === "text_size") fontSize = args[0];
    else if (m === "text_color") color = args[0];
  }
  tvStyle.push(`font-size:${fontSize}px`, `color:${color}`);
  return `<div${id ? ` id="${escapeHtml(id)}"` : ""} style="${tvStyle.join(";")}">${renderMarkdownText(rawText)}</div>`;
}

function applyScreenshotLayoutTweaks(id, node, tag, style) {
  // Board 6-column fit adjustment so all 6 columns (including Done + Archive done (2)) appear cleanly at 1440px width.
  if (id === "board-columns-scroll") {
    style.push("padding:8px", "gap:6px");
  }
  if (
    id &&
    id.startsWith("board-col-") &&
    !id.startsWith("board-col-hdr-") &&
    !id.startsWith("board-col-list-") &&
    !id.startsWith("board-col-badge-")
  ) {
    style.push("min-width:184px");
  }
  if (id && id.startsWith("board-col-hdr-")) {
    style.push("padding:8px 8px", "gap:4px");
  }

  // Compact Create Temp modal spacing slightly so Launch Target + Form up through Edit FileRegex fit cleanly.
  if (id === "ov-create-temp-scroll") {
    style.push("gap:5px", "padding:8px 14px");
  }
  if (id === "ov-create-temp-launch-card" || id === "ov-create-temp-agent-section") {
    style.push("padding:6px 10px", "gap:3px");
  }
  if (id === "ov-temp-ed-form-scroll") {
    style.push("gap:3px");
  }
  // Config compact vertical spacing so cards fit cleanly at 1440x900.
  if (id === "config-scroll") {
    style.push("padding:11px 14px", "gap:9px");
  }
  if (id && id.startsWith("config-card-")) {
    style.push("padding:10px 13px", "gap:7px");
  }
  if (id === "cfg-shepherd-prompt-input") {
    style.push("min-height:54px");
  }
  // Avoid orphan clipped WHEN TO USE heading at the bottom of Agents Studio form.
  if (id === "studio-ed-form-fields") {
    style.push("gap:12px");
  }
  // Keep Inbox structured prompt action buttons on a single crisp row without dangling Reply...
  if (
    tag === "h_flex" &&
    node._children.some((c) => typeof c === "object" && c?._id?.endsWith("-submit-answers"))
  ) {
    style.push("gap:4px");
  }
  if (
    id &&
    (id.startsWith("inbox-prompt-") || id.startsWith("inbox-blocked-")) &&
    (id.endsWith("-submit-answers") ||
      id.endsWith("-enter") ||
      id.endsWith("-esc") ||
      id.endsWith("-reply-toggle") ||
      id.endsWith("-reply-close") ||
      id.startsWith("inbox-blocked-room-") ||
      id.startsWith("inbox-blocked-peek-"))
  ) {
    style.push("padding-left:6px", "padding-right:6px");
  }
}

export function renderNodeToHtml(node, opts = {}) {
  if (node === null || node === undefined || typeof node === "boolean") return "";
  if (typeof node === "string" || typeof node === "number") {
    return escapeHtml(sanitizeText(String(node)));
  }
  if (!node.__isElement) return "";

  const tag = node.tag;
  const id = sanitizeText(node._id || "");

  if (tag === "svg") return renderSvgHtml(node, id);

  if (tag === "Input" || tag === "Textarea") {
    const st = node._props?.state;
    const rawVal = st && typeof st.value === "function" ? st.value() : "";
    const val = sanitizeText(rawVal);
    const placeholder = sanitizeText(st?._placeholder || "");
    let fontSize = tag === "Input" ? 12 : 11.5;
    let color = GRAPHITE_THEME.foreground;
    for (const [m, args] of node._calls) {
      if (m === "text_size") fontSize = args[0];
      else if (m === "text_color") color = args[0];
    }
    const displayText = val || placeholder;
    const textColor = val ? color : GRAPHITE_THEME.dim;
    if (tag === "Input") {
      return `<div style="flex:1;min-width:0;font-size:${fontSize}px;color:${textColor};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(displayText)}</div>`;
    }
    return `<div style="width:100%;height:100%;font-size:${fontSize}px;line-height:1.45;color:${textColor};white-space:pre-wrap;overflow:hidden;">${escapeHtml(displayText)}</div>`;
  }

  if (tag === "Editor") {
    const st = node._props?.state;
    const rawVal = st && typeof st.value === "function" ? st.value() : "";
    const val = sanitizeText(rawVal);
    const lines = val.split("\n");
    const rowsHtml = lines
      .map(
        (ln, idx) =>
          `<div style="display:flex;gap:12px;"><span style="width:24px;text-align:right;color:${GRAPHITE_THEME.dim};user-select:none;flex:none;">${idx + 1}</span><span style="white-space:pre-wrap;word-break:break-word;">${escapeHtml(ln)}</span></div>`,
      )
      .join("");
    return `<div style="width:100%;height:100%;padding:8px 10px;font-family:'SF Mono',Menlo,Monaco,monospace;font-size:11.5px;line-height:1.5;color:${GRAPHITE_THEME.foreground};overflow:hidden;">${rowsHtml}</div>`;
  }

  if (tag === "TextView") return renderTextViewHtml(node, id);

  // Popup wrapper: behaves as inline-flex (or full-width when trigger uses w_full)
  if (tag === "Popup") {
    const triggerChild = node._children?.[0];
    const hasWFull = Boolean(
      triggerChild &&
      Array.isArray(triggerChild._calls) &&
      triggerChild._calls.some(([m]) => m === "w_full"),
    );
    const popupStyle = hasWFull
      ? "position:relative;display:flex;width:100%;flex-direction:column;"
      : "position:relative;display:inline-flex;flex:none;";
    const childrenHtml = node._children.map((c) => renderNodeToHtml(c, opts)).join("");
    return `<div${id ? ` id="${escapeHtml(id)}"` : ""} style="${popupStyle}">${childrenHtml}</div>`;
  }

  const style = [];
  if (tag === "v_flex") {
    style.push("display:flex", "flex-direction:column", "min-width:0");
  } else if (tag === "h_flex") {
    style.push("display:flex", "flex-direction:row", "min-width:0");
  }

  let borderSides = { top: 0, right: 0, bottom: 0, left: 0 };
  let borderColor = GRAPHITE_THEME.border;
  let isTruncate = false;
  let hasBorder = false;
  let hasFlex1 = false;
  let hasFlex = tag === "v_flex" || tag === "h_flex";
  let hasBg = false;
  let hasSmallText = false;

  for (const [m, args] of node._calls) {
    const a = args[0];
    switch (m) {
      case "size_full":
        style.push("width:100%", "height:100%");
        break;
      case "w_full":
        style.push("width:100%");
        break;
      case "h_full":
        style.push("height:100%");
        break;
      case "w":
        style.push(`width:${a}px`);
        break;
      case "h":
        style.push(`height:${a}px`);
        break;
      case "size":
        style.push(`width:${a}px`, `height:${a}px`);
        break;
      case "min_w":
        style.push(`min-width:${a}px`);
        break;
      case "min_h":
        style.push(`min-height:${a}px`);
        break;
      case "max_w":
        style.push(`max-width:${a}px`);
        break;
      case "flex":
        hasFlex = true;
        style.push("display:flex");
        break;
      case "flex_1":
        hasFlex1 = true;
        style.push("flex:1 1 0%");
        break;
      case "flex_none":
        style.push("flex:none");
        break;
      case "flex_wrap":
        style.push("flex-wrap:wrap");
        break;
      case "items_center":
        style.push("align-items:center");
        break;
      case "items_end":
        style.push("align-items:flex-end");
        break;
      case "justify_between":
        style.push("justify-content:space-between");
        break;
      case "justify_center":
        style.push("justify-content:center");
        break;
      case "justify_end":
        style.push("justify-content:flex-end");
        break;
      case "gap":
        style.push(`gap:${a}px`);
        break;
      case "p":
        style.push(`padding:${a}px`);
        break;
      case "px":
        style.push(`padding-left:${a}px`, `padding-right:${a}px`);
        break;
      case "py":
        style.push(`padding-top:${a}px`, `padding-bottom:${a}px`);
        break;
      case "pt":
        style.push(`padding-top:${a}px`);
        break;
      case "pb":
        style.push(`padding-bottom:${a}px`);
        break;
      case "pl":
        style.push(`padding-left:${a}px`);
        break;
      case "pr":
        style.push(`padding-right:${a}px`);
        break;
      case "mx":
        style.push(`margin-left:${a}px`, `margin-right:${a}px`);
        break;
      case "my":
        style.push(`margin-top:${a}px`, `margin-bottom:${a}px`);
        break;
      case "mt":
        style.push(`margin-top:${a}px`);
        break;
      case "mb":
        style.push(`margin-bottom:${a}px`);
        break;
      case "ml":
        style.push(`margin-left:${a}px`);
        break;
      case "ml_auto":
        style.push("margin-left:auto");
        break;
      case "border_1":
        borderSides = { top: 1, right: 1, bottom: 1, left: 1 };
        hasBorder = true;
        break;
      case "border":
        borderSides = { top: a, right: a, bottom: a, left: a };
        hasBorder = true;
        break;
      case "border_t":
        borderSides.top = a;
        hasBorder = true;
        break;
      case "border_b":
        borderSides.bottom = a;
        hasBorder = true;
        break;
      case "border_r":
        borderSides.right = a;
        hasBorder = true;
        break;
      case "border_l":
        borderSides.left = a;
        hasBorder = true;
        break;
      case "shadow_lg":
        style.push("box-shadow:0 14px 36px rgba(0,0,0,0.58)");
        break;
      case "border_color":
        borderColor = a;
        break;
      case "rounded":
        style.push(`border-radius:${a}px`);
        break;
      case "rounded_b":
        style.push(`border-bottom-left-radius:${a}px`, `border-bottom-right-radius:${a}px`);
        break;
      case "bg":
        hasBg = true;
        style.push(`background-color:${a}`);
        break;
      case "text_color":
        style.push(`color:${a}`);
        break;
      case "text_size":
        if (a <= 11.5) hasSmallText = true;
        style.push(`font-size:${a}px`, "line-height:1.35");
        break;
      case "font_medium":
        style.push("font-weight:500");
        break;
      case "font_semibold":
        style.push("font-weight:600");
        break;
      case "text_center":
        style.push("text-align:center");
        break;
      case "truncate":
        isTruncate = true;
        style.push("overflow:hidden", "text-overflow:ellipsis", "white-space:nowrap");
        break;
      case "opacity":
        style.push(`opacity:${a}`);
        break;
      case "overflow_hidden":
        style.push("overflow:hidden");
        break;
      case "overflow_y_scrollbar":
        style.push("overflow-y:auto");
        break;
      case "overflow_x_scrollbar":
        style.push("overflow-x:auto");
        break;
      default:
        break;
    }
  }

  if (hasBorder) {
    style.push(
      "border-style:solid",
      `border-color:${borderColor}`,
      `border-top-width:${borderSides.top}px`,
      `border-right-width:${borderSides.right}px`,
      `border-bottom-width:${borderSides.bottom}px`,
      `border-left-width:${borderSides.left}px`,
    );
  }

  applyScreenshotLayoutTweaks(id, node, tag, style);

  // Keep short inline badges/pills/IDs from shrinking or breaking mid-word inside flex rows.
  const singleText =
    node._children.length === 1 &&
    (typeof node._children[0] === "string" || typeof node._children[0] === "number")
      ? String(node._children[0])
      : "";
  if (singleText && !hasFlex1 && !isTruncate && singleText.length <= 28 && (hasBg || hasSmallText)) {
    style.push("flex-shrink:0", "white-space:nowrap");
  } else if (
    singleText &&
    (id.includes("-pill-") || id.includes("-btn-") || id.includes("-filter-") || id.includes("-mode-") || id.includes("-tab-") || id.includes("-act-"))
  ) {
    style.push("flex-shrink:0", "white-space:nowrap");
  }

  // Allow inbox message header metadata rows to wrap cleanly instead of squishing badges.
  if (tag === "h_flex" && singleText === "" && id === "" && node._children.some((c) => typeof c === "object" && c?._id?.includes("inbox-msg-"))) {
    style.push("flex-wrap:wrap", "row-gap:3px");
  }

  if (!isTruncate && (tag === "div" || tag === "v_flex" || tag === "h_flex")) {
    style.push("overflow-wrap:break-word");
  }

  // Wrap primitive text children inside flex containers so CSS flex gap applies between sibling strings.
  const childrenHtml = node._children
    .map((c) => {
      if (hasFlex && (typeof c === "string" || typeof c === "number")) {
        return `<span style="white-space:nowrap;">${escapeHtml(sanitizeText(String(c)))}</span>`;
      }
      return renderNodeToHtml(c, opts);
    })
    .join("");
  return `<div${id ? ` id="${escapeHtml(id)}"` : ""} style="${style.join(";")}">${childrenHtml}</div>`;
}

export function wrapDesktopShell({
  sidebarHtml,
  stageHtml,
  statusRight = "dev-box-01  |  acme-api  |  7 live terminals",
  overlayHtml = "",
  extraScript = "",
}) {
  const t = GRAPHITE_THEME;
  const trafficLights = `
    <div style="position:absolute;top:13px;left:14px;display:flex;gap:8px;z-index:20;">
      <span style="width:12px;height:12px;border-radius:6px;background:#ff5f57;display:inline-block;"></span>
      <span style="width:12px;height:12px;border-radius:6px;background:#febc2e;display:inline-block;"></span>
      <span style="width:12px;height:12px;border-radius:6px;background:#28c840;display:inline-block;"></span>
    </div>
  `;
  const statusStrip = `
    <div style="height:28px;flex:none;background:${t.chrome};border-top:1px solid ${t.border};padding:0 12px;display:flex;align-items:center;justify-content:space-between;font-size:11px;color:${t.muted};">
      <div style="display:flex;align-items:center;gap:10px;">
        <span style="display:inline-flex;align-items:center;gap:5px;"><span style="width:7px;height:7px;border-radius:4px;background:${t.done};display:inline-block;"></span><strong style="color:${t.foreground};font-weight:600;">team</strong></span>
        <span style="color:${t.dim};">bd serve: online</span>
        <span style="color:${t.dim};">team-hub: online</span>
      </div>
      <div style="color:${t.dim};">${escapeHtml(statusRight)}</div>
    </div>
  `;
  return `<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body {
    width: 1440px;
    height: 900px;
    overflow: hidden;
    background: ${t.canvas};
    color: ${t.foreground};
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", system-ui, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
</style>
</head>
<body>
  <div style="position:relative;width:1440px;height:900px;display:flex;flex-direction:row;background:${t.canvas};overflow:hidden;">
    ${trafficLights}
    <div style="width:280px;flex:none;height:100%;background:${t.chrome};border-right:1px solid ${t.border};overflow:hidden;">
      ${sidebarHtml}
    </div>
    <div style="flex:1;min-width:0;height:100%;display:flex;flex-direction:column;overflow:hidden;">
      <div style="flex:1;min-height:0;overflow:hidden;">
        ${stageHtml}
      </div>
      ${statusStrip}
    </div>
    ${overlayHtml}
  </div>
  ${extraScript}
</body>
</html>`;
}

export function resolveChromeBin({
  env = process.env,
  platform = process.platform,
  existsSync = fs.existsSync,
  accessSync = fs.accessSync,
} = {}) {
  const isExecutable = (candidate) => {
    if (!candidate || !existsSync(candidate)) return false;
    if (platform === "win32") return true;
    try {
      accessSync(candidate, fs.constants.X_OK);
      return true;
    } catch {
      return false;
    }
  };

  const findOnPath = (cmdNames) => {
    const pathVar = env.PATH || env.Path || "";
    if (!pathVar) return "";
    const dirs = pathVar.split(path.delimiter).filter(Boolean);
    for (const dir of dirs) {
      for (const name of cmdNames) {
        const full = path.join(dir, name);
        if (isExecutable(full)) return full;
      }
    }
    return "";
  };

  const envBin = String(env.CHROME_BIN || "").trim();
  if (envBin) {
    if (envBin.includes("/") || envBin.includes("\\") || existsSync(envBin)) {
      if (isExecutable(envBin)) return envBin;
      throw new Error(`CHROME_BIN does not point to an executable Chrome binary: ${envBin}`);
    }
    const fromPath = findOnPath([envBin]);
    if (fromPath) return fromPath;
    throw new Error(`CHROME_BIN command not found on PATH: ${envBin}`);
  }

  const fixedCandidates =
    platform === "darwin"
      ? [
          "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
        ]
      : platform === "win32"
        ? [
            path.join(env.PROGRAMFILES || "C:\\Program Files", "Google\\Chrome\\Application\\chrome.exe"),
            path.join(env["PROGRAMFILES(X86)"] || "C:\\Program Files (x86)", "Google\\Chrome\\Application\\chrome.exe"),
            path.join(env.LOCALAPPDATA || "", "Google\\Chrome\\Application\\chrome.exe"),
          ].filter(Boolean)
        : [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
          ];

  for (const candidate of fixedCandidates) {
    if (isExecutable(candidate)) return candidate;
  }

  const pathCmds =
    platform === "win32"
      ? ["chrome.exe", "msedge.exe"]
      : ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"];
  const found = findOnPath(pathCmds);
  if (found) return found;

  throw new Error(
    "Google Chrome/Chromium executable not found. Set CHROME_BIN or install google-chrome / chromium on PATH.",
  );
}

export function renderScreenshots(shots, { outDir = DEFAULT_OUT_DIR, chromeBin = resolveChromeBin() } = {}) {
  fs.mkdirSync(outDir, { recursive: true });
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "herdr-doc-shots-"));
  const profileDir = path.join(tmpDir, "chrome-profile");

  try {
    for (const shot of shots) {
      const html = shot.build();
      assertSanitized(html, shot.name);
      const htmlPath = path.join(tmpDir, shot.name.replace(/\.png$/, ".html"));
      const outPath = path.join(outDir, shot.name);
      const tmpOut = path.join(tmpDir, shot.name);
      fs.writeFileSync(htmlPath, html, "utf8");
      try {
        execFileSync(
          chromeBin,
          [
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-crash-reporter",
            `--user-data-dir=${profileDir}`,
            `--screenshot=${tmpOut}`,
            "--window-size=1440,900",
            "--force-device-scale-factor=2",
            "--hide-scrollbars",
            `file://${htmlPath}`,
          ],
          { stdio: "pipe" },
        );
      } catch (err) {
        if (!fs.existsSync(tmpOut) || fs.statSync(tmpOut).size < 1024) {
          throw err;
        }
      }
      fs.copyFileSync(tmpOut, outPath);
      const stat = fs.statSync(outPath);
      console.log(`Rendered ${outPath} (${stat.size} bytes)`);
    }
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
}
