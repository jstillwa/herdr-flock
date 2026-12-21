import "./_node_test_setup.mjs";
import { registerHooks } from "node:module";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const nativeSetTimeout = globalThis.setTimeout;

export function shellUnavailableSetTimeout() {
  throw new Error("setTimeout is not available in the shell");
}

const VALID_MACHINE_LAYOUTS = new Set(["loading", "ready", "unavailable"]);
const VALID_WINDOW_PLATFORMS = new Set(["linux", "macos", "windows"]);
const VALID_WINDOW_TITLEBARS = new Set(["system", "none"]);
const GPUI_KIT_METHODS_CACHE = new Map();
const LOADER_FILE_PATH = fileURLToPath(import.meta.url);
const COLOR_ELEMENT_METHODS = new Set(["bg", "border_color", "text_color", "text_bg"]);
const HEX_COLOR_RE = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const HEX_SUFFIX_RE = /^[0-9a-fA-F]+$/;
const NON_COLOR_THEME_KEYS = new Set(["appearance", "is_dark", "spacing", "radius", "typography"]);

function formatBadColorValue(val) {
  if (typeof val === "string") return JSON.stringify(val);
  if (val === undefined) return "undefined";
  if (val === null) return "null";
  if (typeof val === "symbol" || typeof val === "function") return String(val);
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

function getCallerLocation() {
  const stack = new Error().stack || "";
  for (const rawLine of stack.split("\n").slice(1)) {
    const line = rawLine.trim();
    if (!line.startsWith("at ")) continue;
    const match = line.match(/\((.+):(\d+):(\d+)\)$/) || line.match(/^at\s+(.+):(\d+):(\d+)$/);
    if (!match) continue;
    let filePath = match[1];
    const lineNo = match[2];
    const colNo = match[3];
    if (filePath.startsWith("file://")) {
      try {
        filePath = fileURLToPath(filePath);
      } catch {
        // Keep raw URL
      }
    }
    if (
      filePath === LOADER_FILE_PATH
      || filePath.startsWith("herdr-mock://")
      || filePath.startsWith("node:")
    ) {
      continue;
    }
    const rel = path.relative(process.cwd(), filePath);
    const displayPath = rel && !rel.startsWith("..") ? rel : filePath;
    return `${displayPath}:${lineNo}:${colNo}`;
  }
  return "<unknown>";
}

function collectThemeColors(theme) {
  const colors = new Set();
  const seen = new Set();
  const visit = (val) => {
    if (typeof val === "string") {
      if (val.length > 0) colors.add(val);
      return;
    }
    if (!val || typeof val !== "object" || seen.has(val)) return;
    seen.add(val);
    if (Array.isArray(val)) {
      for (const item of val) visit(item);
      return;
    }
    for (const [k, v] of Object.entries(val)) {
      if (val === theme && NON_COLOR_THEME_KEYS.has(k)) continue;
      visit(v);
    }
  };
  visit(theme);
  return colors;
}

export function isValidColorValue(value, theme = globalThis.__HERDR_TEST_ENV__?.theme) {
  if (typeof value !== "string") return false;
  if (HEX_COLOR_RE.test(value)) return true;
  const themeColors = collectThemeColors(theme);
  if (themeColors.has(value)) return true;
  for (const tc of themeColors) {
    if (tc.startsWith("#") && value.startsWith(tc)) {
      const suffix = value.slice(tc.length);
      if (suffix.length > 0 && HEX_SUFFIX_RE.test(suffix) && value.length - 1 <= 8) {
        return true;
      }
    }
  }
  return false;
}

function validateColorArg(methodName, value, env) {
  if (isValidColorValue(value, env?.theme)) return;
  const loc = getCallerLocation();
  throw new TypeError(
    `Invalid color ${formatBadColorValue(value)} passed to ${methodName}() in ${loc}: expected a #rgb/#rrggbb/#rrggbbaa hex literal, an active theme color, or a theme color + hex alpha suffix`,
  );
}

export function resolveGpuiKitDtsPath(explicitPath = null) {
  const candidates = [];
  if (typeof explicitPath === "string" && explicitPath.trim()) {
    candidates.push(explicitPath.trim());
  }
  if (typeof process.env.HERDR_GPUI_KIT_DTS === "string" && process.env.HERDR_GPUI_KIT_DTS.trim()) {
    candidates.push(process.env.HERDR_GPUI_KIT_DTS.trim());
  }
  const hasExplicitAppHome = Boolean(process.env.HERDR_APP_HOME && process.env.HERDR_APP_HOME.trim());
  const appHome = (process.env.HERDR_APP_HOME || path.join(os.homedir(), ".config", "herdr-app")).trim();
  if (appHome) {
    candidates.push(path.join(appHome, "gpui-kit.d.ts"));
  }
  if (!hasExplicitAppHome) {
    candidates.push(path.join(process.cwd(), "gpui-kit.d.ts"));
    candidates.push(path.join(process.cwd(), "herdr", "mods", "team", "gpui-kit.d.ts"));
  }

  for (const candidate of candidates) {
    try {
      if (candidate && fs.statSync(candidate).isFile()) {
        return candidate;
      }
    } catch {
      // Ignore missing candidates
    }
  }
  return null;
}

export function loadGpuiKitElementMethods(dtsPath) {
  if (!dtsPath) return null;
  if (GPUI_KIT_METHODS_CACHE.has(dtsPath)) {
    return GPUI_KIT_METHODS_CACHE.get(dtsPath);
  }
  const src = fs.readFileSync(dtsPath, "utf8");
  const methods = new Set();
  let inInterface = false;
  for (const line of src.split(/\r?\n/)) {
    if (/^\s*export interface (?:NativeElement|Element|TextViewElement)\b/.test(line)) {
      inInterface = true;
      continue;
    }
    if (inInterface && /^\s{2}\}\s*$/.test(line)) {
      inInterface = false;
      continue;
    }
    if (inInterface) {
      const m = line.match(/^\s{4}([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:<|\()/);
      if (m) methods.add(m[1]);
    }
  }
  GPUI_KIT_METHODS_CACHE.set(dtsPath, methods);
  return methods;
}

export function validateMachines(list) {
  if (!Array.isArray(list)) {
    throw new TypeError("herdr.machines() must be an array");
  }
  for (let i = 0; i < list.length; i += 1) {
    const entry = list[i];
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
      throw new TypeError(
        `Invalid herdr.machines()[${i}]: expected { name: string | null, layout: "loading" | "ready" | "unavailable" }`,
      );
    }
    if (entry.name !== null && typeof entry.name !== "string") {
      throw new TypeError(`Invalid herdr.machines()[${i}].name: expected string | null`);
    }
    if (!VALID_MACHINE_LAYOUTS.has(entry.layout)) {
      throw new TypeError(
        `Invalid herdr.machines()[${i}].layout '${String(entry.layout)}': expected "loading" | "ready" | "unavailable"`,
      );
    }
  }
  return list;
}

export function validateWindow(win) {
  if (win === null) return null;
  if (!win || typeof win !== "object" || Array.isArray(win)) {
    throw new TypeError("herdr.window() must be an object or null");
  }
  if (!VALID_WINDOW_PLATFORMS.has(win.platform)) {
    throw new TypeError(`Invalid herdr.window().platform '${String(win.platform)}'`);
  }
  if (!VALID_WINDOW_TITLEBARS.has(win.titlebar)) {
    throw new TypeError(`Invalid herdr.window().titlebar '${String(win.titlebar)}'`);
  }
  for (const key of ["buttons", "maximized", "fullscreen", "active", "visible"]) {
    if (typeof win[key] !== "boolean") {
      throw new TypeError(`Invalid herdr.window().${key}: expected boolean`);
    }
  }
  return win;
}

function makeElement(tag, initial = {}) {
  const node = {
    __isElement: true,
    tag,
    _id: null,
    _children: [],
    _handlers: {},
    _props: { ...initial },
    _calls: [],
  };
  const proxy = new Proxy(node, {
    get(target, prop) {
      if (typeof prop === "symbol") return Reflect.get(target, prop);
      if (prop === "then" || prop === "toJSON") return undefined;
      if (prop === "valueOf" || prop === "toString" || prop === "constructor" || prop === "hasOwnProperty") {
        return Reflect.get(target, prop);
      }
      if (prop === "__isElement" || prop === "tag" || prop === "_id" || prop === "_handlers" || prop === "_props" || prop === "_calls") {
        return target[prop];
      }
      if (prop === "_children") {
        if (target.tag === "Popover" || target.tag === "Popup") {
          const out = [];
          if (target._props.trigger) out.push(target._props.trigger);
          const isOpen =
            target.tag === "Popover"
              ? Boolean(target._props.open)
              : target._props.open !== false;
          if (isOpen && target._props.content) out.push(target._props.content);
          if (target._children.length) out.push(...target._children);
          return out;
        }
        return target._children;
      }
      const env = globalThis.__HERDR_TEST_ENV__;
      const validMethods = env?.validElementMethods;
      if (env?.validateElementMethods !== false && validMethods instanceof Set) {
        const methodName = String(prop);
        if (!validMethods.has(methodName)) {
          throw new TypeError(`Unknown gpui-kit element method '${methodName}' on <${target.tag}>`);
        }
      }
      if (prop === "id") {
        return (val) => {
          target._id = val;
          return proxy;
        };
      }
      if (prop === "open") {
        return (val) => {
          target._props.open = Boolean(val);
          target._calls.push(["open", [val]]);
          return proxy;
        };
      }
      if (prop === "anchor") {
        return (val) => {
          target._props.anchor = val;
          target._calls.push(["anchor", [val]]);
          return proxy;
        };
      }
      if (prop === "overlay_closable") {
        return (val) => {
          target._props.overlay_closable = Boolean(val);
          target._calls.push(["overlay_closable", [val]]);
          return proxy;
        };
      }
      if (prop === "trigger") {
        return (el) => {
          target._props.trigger = el || null;
          return proxy;
        };
      }
      if (prop === "content") {
        return (el) => {
          target._props.content = el || null;
          return proxy;
        };
      }
      if (prop === "on_open_change") {
        return (fn) => {
          target._handlers.open_change = fn;
          return proxy;
        };
      }
      if (prop === "child") {
        return (c) => {
          const isValid = typeof c === "string" || (c && typeof c === "object" && c.__isElement === true);
          if (!isValid) {
            throw new TypeError("child(value) expects an element, a string, or an entity from cx.new(Class, props)");
          }
          target._children.push(c);
          return proxy;
        };
      }
      if (prop === "children") {
        return (arr) => {
          if (arr && typeof arr[Symbol.iterator] === "function") {
            for (const c of arr) {
              const isValid = typeof c === "string" || (c && typeof c === "object" && c.__isElement === true);
              if (!isValid) {
                throw new TypeError("child(value) expects an element, a string, or an entity from cx.new(Class, props)");
              }
              target._children.push(c);
            }
          }
          return proxy;
        };
      }
      if (prop === "when") {
        return (cond, fn) => {
          if (cond && typeof fn === "function") {
            return fn(proxy) || proxy;
          }
          return proxy;
        };
      }
      if (prop === "on_click") {
        return (fn) => {
          target._handlers.click = fn;
          return proxy;
        };
      }
      if (prop === "on_mouse_down") {
        return (btn, fn) => {
          target._handlers[`mouse_down:${btn}`] = fn;
          return proxy;
        };
      }
      if (prop === "on_mouse_down_out") {
        return (fn) => {
          target._handlers.mouse_down_out = fn;
          return proxy;
        };
      }
      if (prop === "on_key_down") {
        return (fn) => {
          target._handlers.key_down = fn;
          return proxy;
        };
      }
      if (prop === "hover" || prop === "active" || prop === "focus") {
        return (fn) => {
          if (typeof fn === "function") fn(makeElement(String(prop)));
          return proxy;
        };
      }
      if (COLOR_ELEMENT_METHODS.has(prop)) {
        return (val, ...rest) => {
          validateColorArg(String(prop), val, env);
          target._calls.push([String(prop), [val, ...rest]]);
          return proxy;
        };
      }
      return (...args) => {
        target._calls.push([String(prop), args]);
        return proxy;
      };
    },
  });
  return proxy;
}

function makeTextState(kind, opts = {}) {
  let current = String(opts?.value ?? "");
  const listeners = {};
  let focusedState = false;
  let rows = opts?.rows ?? 1;
  let softWrap = Boolean(opts?.soft_wrap);
  let selectedRange = { start: 0, end: 0 };
  let released = false;

  return {
    kind,
    value() {
      return current;
    },
    set_value(nextVal) {
      const env = globalThis.__HERDR_TEST_ENV__;
      env.setValueCalls += 1;
      if (env.inRender) {
        env.setValueCallsDuringRender += 1;
        env.renderSetValueTraces.push({
          kind,
          value: String(nextVal ?? ""),
          stack: new Error().stack,
        });
      }
      current = String(nextVal ?? "");
    },
    selected_range() {
      return selectedRange;
    },
    set_selected_range(r) {
      selectedRange = r ? { start: Number(r.start) || 0, end: Number(r.end) || 0 } : { start: 0, end: 0 };
    },
    release() {
      released = true;
      return true;
    },
    is_released() {
      return released;
    },
    on(eventName, fn) {
      if (!listeners[eventName]) listeners[eventName] = [];
      listeners[eventName].push(fn);
    },
    focus() {
      focusedState = true;
    },
    blur() {
      focusedState = false;
    },
    is_focused() {
      return focusedState;
    },
    set_rows(r) {
      rows = r;
    },
    get_rows() {
      return rows;
    },
    set_soft_wrap(flag) {
      softWrap = Boolean(flag);
    },
    get_soft_wrap() {
      return softWrap;
    },
    _emit(eventName, ev, cx) {
      for (const fn of listeners[eventName] || []) {
        fn(ev, cx);
      }
    },
  };
}

export function defaultTheme() {
  return {
    canvas: "#101014",
    chrome: "#16161c",
    surface: "#1c1c24",
    raised: "#24242e",
    background: "#121218",
    popover: "#181820",
    foreground: "#e4e4ef",
    muted: "#9a9ab0",
    dim: "#6c6c82",
    border: "#2c2c38",
    input: "#363644",
    hover: "#2a2a36",
    selected: "#313146",
    selection: "#313146",
    accent: "#5b8af5",
    accent_foreground: "#ffffff",
    solid: "#5b8af5",
    solid_foreground: "#ffffff",
    blocked: "#ef5350",
    working: "#f5a623",
    done: "#4caf50",
    idle: "#6c6c82",
    unknown: "#6c6c82",
    ansi0: "#1c1c24",
    ansi1: "#ef5350",
    ansi2: "#4caf50",
    ansi3: "#f5a623",
    ansi4: "#5b8af5",
    ansi5: "#ab47bc",
    ansi6: "#26c6da",
    ansi7: "#e4e4ef",
    ansi8: "#6c6c82",
    ansi9: "#ef5350",
    ansi10: "#4caf50",
    ansi11: "#f5a623",
    ansi12: "#5b8af5",
    ansi13: "#ab47bc",
    ansi14: "#26c6da",
    ansi15: "#ffffff",
  };
}

export function defaultWindow() {
  return {
    platform: "macos",
    titlebar: "system",
    buttons: false,
    maximized: false,
    fullscreen: false,
    active: true,
    visible: true,
  };
}

export function createMockCx(env) {
  const cx = {
    notifyCount: 0,
    stopped: false,
    focus_handle() {
      return {
        focusedCount: 0,
        focus() {
          this.focusedCount += 1;
        },
      };
    },
    notify() {
      cx.notifyCount += 1;
      env.notifyCount += 1;
    },
    stop_propagation() {
      cx.stopped = true;
    },
    write_to_clipboard(txt) {
      env.clipboard = String(txt ?? "");
    },
    paint_path(path, background) {
      return makeElement("paint_path", { path, background });
    },
    theme() {
      const t = env.theme || {};
      if (t.colors && typeof t.colors === "object") return t;
      return { ...t, colors: t };
    },
    sleep(ms = 0) {
      return new Promise((resolve) => {
        const delay = Math.max(0, Number(ms) || 0);
        const t = nativeSetTimeout(resolve, delay);
        if (delay >= 500 && t && typeof t.unref === "function") t.unref();
      });
    },
    timer: {
      after(ms, fn) {
        const rec = {
          type: "after",
          ms,
          fn,
          ran: false,
          canceled: false,
          cancel() {
            rec.canceled = true;
          },
          is_done() {
            return rec.ran || rec.canceled;
          },
        };
        env.timers.push(rec);
        return rec;
      },
      every(ms, fn) {
        const rec = {
          type: "every",
          ms,
          fn,
          canceled: false,
          cancel() {
            rec.canceled = true;
          },
          is_done() {
            return rec.canceled;
          },
        };
        env.timers.push(rec);
        return rec;
      },
    },
    spawn(fn) {
      const asyncCx = createMockCx(env);
      const p = Promise.resolve().then(() => fn(asyncCx));
      env.totalSpawns += 1;
      env.spawns.push(p);
      return p;
    },
  };
  return cx;
}

export function resetHerdrTestEnv(overrides = {}) {
  const allowSetTimeout = Boolean(overrides.allowSetTimeout);
  globalThis.setTimeout = allowSetTimeout ? nativeSetTimeout : shellUnavailableSetTimeout;

  let validateElementMethods = overrides.validateElementMethods;
  if (validateElementMethods === undefined) {
    if (process.env.HERDR_VALIDATE_GPUI_METHODS === "0") {
      validateElementMethods = false;
    } else if (process.env.HERDR_VALIDATE_GPUI_METHODS === "1") {
      validateElementMethods = true;
    } else {
      validateElementMethods = "auto";
    }
  }

  let validElementMethods = overrides.validElementMethods ?? null;
  if (validateElementMethods !== false && !(validElementMethods instanceof Set)) {
    const dtsPath = resolveGpuiKitDtsPath(overrides.gpuiKitDtsPath ?? null);
    if (dtsPath) {
      validElementMethods = loadGpuiKitElementMethods(dtsPath);
    } else if (validateElementMethods === true) {
      throw new Error("gpui-kit.d.ts not found for validateElementMethods=true");
    }
  }

  const env = {
    checking: false,
    agents: [],
    spaces: [],
    panes: [],
    terminals: [],
    focused: null,
    machines: [],
    props: { role: "sidebar" },
    theme: defaultTheme(),
    settings: { font_family: "monospace" },
    window: defaultWindow(),
    home: "/Users/test",
    allowSetTimeout,
    nativeSetTimeout,
    validateElementMethods,
    validElementMethods,
    sharedMap: new Map(),
    sharedCalls: [],
    runCalls: [],
    hcCalls: [],
    execCalls: [],
    openOverlayCalls: [],
    closeOverlayCalls: [],
    notifyCalls: [],
    setBadgeCalls: [],
    playSoundCalls: [],
    calls: [],
    agentOrder: [],
    timers: [],
    spawns: [],
    totalSpawns: 0,
    notifyCount: 0,
    clipboard: "",
    inRender: false,
    setValueCalls: 0,
    setValueCallsDuringRender: 0,
    renderSetValueTraces: [],
    files: new Map(),
    writeTextFileCalls: [],
    readTextFileImpl: async (path) => {
      const e = globalThis.__HERDR_TEST_ENV__;
      return e.files.has(path) ? e.files.get(path) : null;
    },
    writeTextFileImpl: async (path, text, expected) => {
      const e = globalThis.__HERDR_TEST_ENV__;
      const current = e.files.has(path) ? e.files.get(path) : null;
      if (current !== expected) {
        throw new Error(`stale snapshot for ${path}`);
      }
      e.files.set(path, String(text ?? ""));
      return null;
    },
    hcImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
    execImpl: async () => ({ code: 0, stdout: "", stderr: "" }),
    // herdr.knownAgents(opts) test boundary (items mirror api/herdr.d.ts:
    // { key, name, icon, tint, tile, color, shell, agent, run, installed }).
    knownAgents: [],
    knownAgentsByMachine: {},
    knownAgentsImpl: null,
    knownAgentsCalls: [],
    netConnectImpl: null,
    pickFolderCalls: [],
    pickFolderResult: null,
    pickFolderImpl: null,
    pickFilesCalls: [],
    pickFilesResult: null,
    pickFilesImpl: null,
    nextCommandImpl: () => new Promise(() => {}),
    watchFolderImpl: () => new Promise(() => {}),
    __makeElement: makeElement,
    __makeTextState: makeTextState,
    __validateMachines: validateMachines,
    __validateWindow: validateWindow,
    createCx() {
      return createMockCx(env);
    },
    async flushSpawns(opts = {}) {
      const allowRejections = Boolean(opts?.allowRejections);
      const rejections = [];
      while (env.spawns.length > 0) {
        const batch = env.spawns.splice(0, env.spawns.length);
        const results = await Promise.allSettled(batch);
        for (const r of results) {
          if (r.status === "rejected") rejections.push(r.reason);
        }
      }
      if (!allowRejections && rejections.length > 0) {
        if (rejections.length === 1) throw rejections[0];
        throw new AggregateError(
          rejections,
          `flushSpawns encountered ${rejections.length} rejected spawn(s)`,
        );
      }
    },
    runAfterTimers(maxMs = Infinity) {
      for (const t of env.timers) {
        if (t.type === "after" && !t.ran && !t.canceled && t.ms <= maxMs) {
          t.ran = true;
          t.fn(createMockCx(env));
        }
      }
    },
    ...overrides,
  };
  // `omitKnownAgents = true` simulates an older herdr-app without the knownAgents
  // API: the live `knownAgents` export of the herdr mock becomes `undefined`.
  let omitKnownAgents = Boolean(overrides.omitKnownAgents);
  Object.defineProperty(env, "omitKnownAgents", {
    configurable: true,
    enumerable: true,
    get() {
      return omitKnownAgents;
    },
    set(next) {
      omitKnownAgents = Boolean(next);
      if (globalThis.__HERDR_TEST_ENV__ === env) {
        globalThis.__HERDR_SYNC_KNOWN_AGENTS__?.();
      }
    },
  });
  validateMachines(env.machines);
  validateWindow(env.window);
  globalThis.__HERDR_TEST_ENV__ = env;
  globalThis.__HERDR_SYNC_KNOWN_AGENTS__?.();
  return env;
}

if (!globalThis.__HERDR_TEST_ENV__) {
  resetHerdrTestEnv();
}

const VIRTUAL_MODULES = {
  "herdr-mock://herdr": `
    const env = () => globalThis.__HERDR_TEST_ENV__;
    export function agents() { return env().agents; }
    export function spaces() { return env().spaces; }
    export function panes() { return env().panes; }
    export function terminals() { return env().terminals; }
    export function focused() { return env().focused; }
    export function machines() { return env().__validateMachines(env().machines); }
    export function run(cmd, args = {}) {
      const e = env();
      const entry = { cmd, args, at: e.calls.length };
      e.runCalls.push(entry);
      e.calls.push({ kind: "run", ...entry });
    }
    export function shared(key) {
      return env().sharedMap.get(key);
    }
    export function setShared(key, value) {
      const e = env();
      e.sharedCalls.push({ key, value, at: e.calls.length });
      e.sharedMap.set(key, value);
    }
    export function setAgentOrder(order) {
      env().agentOrder = order;
    }
    export function openOverlay(opts) {
      env().openOverlayCalls.push(opts);
    }
    export function closeOverlay(id) {
      const e = env();
      e.closeOverlayCalls.push({ id, at: e.calls.length });
      e.calls.push({ kind: "closeOverlay", id, at: e.calls.length });
    }
    export function props() { return env().props; }
    export function checking() { return Boolean(env().checking); }
    export function theme() { return env().theme; }
    export function settings() { return env().settings; }
    export function window() {
      const e = env();
      if (e.checking) return null;
      return e.__validateWindow(e.window);
    }
    export function home() { return env().home; }
    export function appHome() {
      const e = env();
      return e.appHome ?? (e.home + "/.config/herdr-app");
    }
    export function readTextFile(path) { return env().readTextFileImpl(path); }
    export function writeTextFile(path, text, expected) {
      const e = env();
      e.writeTextFileCalls.push({ path, text, expected });
      return e.writeTextFileImpl(path, text, expected);
    }
    export function hc(args) {
      const e = env();
      const entry = { args, at: e.calls.length };
      e.hcCalls.push(entry);
      e.calls.push({ kind: "hc", ...entry });
      return e.hcImpl(args);
    }
    export function exec(cmd, args, opts) {
      const e = env();
      e.execCalls.push({ cmd, args, opts });
      return e.execImpl(cmd, args, opts);
    }
    export function pickFolder(options) {
      const e = env();
      e.pickFolderCalls.push(options ?? {});
      if (typeof e.pickFolderImpl === "function") return e.pickFolderImpl(options);
      return Promise.resolve(e.pickFolderResult ?? null);
    }
    export function pickFiles(options) {
      const e = env();
      e.pickFilesCalls.push(options ?? {});
      if (typeof e.pickFilesImpl === "function") return e.pickFilesImpl(options);
      return Promise.resolve(e.pickFilesResult ?? null);
    }
    export function notify(opts) {
      env().notifyCalls.push(opts);
    }
    export function setBadge(text) {
      env().setBadgeCalls.push(text);
      return null;
    }
    export function playSound(sound) {
      env().playSoundCalls.push(sound);
      return null;
    }
    export function nextCommand() {
      return env().nextCommandImpl();
    }
    export function watchFolder(path) {
      return env().watchFolderImpl(path);
    }
    async function knownAgentsImpl(opts) {
      const e = env();
      e.knownAgentsCalls.push(opts || {});
      if (typeof e.knownAgentsImpl === "function") return await e.knownAgentsImpl(opts);
      const on = opts?.on ?? "";
      return e.knownAgentsByMachine?.[on] ?? e.knownAgents ?? [];
    }
    export let knownAgents = knownAgentsImpl;
    function syncKnownAgents() {
      const e = env();
      knownAgents = e && e.omitKnownAgents ? undefined : knownAgentsImpl;
    }
    globalThis.__HERDR_SYNC_KNOWN_AGENTS__ = syncKnownAgents;
    syncKnownAgents();
  `,
  "herdr-mock://net": `
    const env = () => globalThis.__HERDR_TEST_ENV__;
    export function connect(host, port) {
      const impl = env().netConnectImpl;
      if (typeof impl !== "function") {
        return Promise.reject(new Error("net.connect unavailable in test env"));
      }
      return impl(host, port);
    }
    export default { connect };
  `,
  "herdr-mock://gpui-kit": `
    const makeEl = (tag, init) => globalThis.__HERDR_TEST_ENV__.__makeElement(tag, init);
    export function div() { return makeEl("div"); }
    export function svg(path) { return makeEl("svg", { path }); }
    export function image(path) { return makeEl("image", { path }); }
    export const PathBuilder = {
      _make(mode, width = 1) {
        const ops = [];
        let dash = null;
        const b = {
          move_to(x, y) { ops.push(["move_to", x, y]); return b; },
          line_to(x, y) { ops.push(["line_to", x, y]); return b; },
          curve_to(tx, ty, cx1, cy1) { ops.push(["curve_to", tx, ty, cx1, cy1]); return b; },
          cubic_bezier_to(tx, ty, cax, cay, cbx, cby) { ops.push(["cubic_bezier_to", tx, ty, cax, cay, cbx, cby]); return b; },
          arc_to(rx, ry, rot, la, sw, tx, ty) { ops.push(["arc_to", rx, ry, rot, la, sw, tx, ty]); return b; },
          add_polygon(pts, closed = true) { ops.push(["add_polygon", pts, closed]); return b; },
          close() { ops.push(["close"]); return b; },
          dash_array(values) { dash = [...(values || [])]; return b; },
          build() { return { __isPath: true, mode, width, ops, dashArray: dash }; },
        };
        return b;
      },
      fill() { return this._make("fill", 0); },
      stroke(width) { return this._make("stroke", width); },
    };
    export const Background = {
      solid(color) { return { __isBackground: true, kind: "solid", color }; },
      stop(color, pct) { return { color, pct }; },
      linear_gradient(angle, from, to) { return { __isBackground: true, kind: "linear_gradient", angle, from, to }; },
      pattern_slash(color, width, interval) { return { __isBackground: true, kind: "pattern_slash", color, width, interval }; },
      checkerboard(color, size) { return { __isBackground: true, kind: "checkerboard", color, size }; },
    };
    export class View {}
  `,
  "herdr-mock://gpui-base": `
    const makeEl = (tag, init) => globalThis.__HERDR_TEST_ENV__.__makeElement(tag, init);
    const makeState = (kind, opts) => globalThis.__HERDR_TEST_ENV__.__makeTextState(kind, opts);
    export function v_flex() { return makeEl("v_flex"); }
    export function h_flex() { return makeEl("h_flex"); }
    export const Popover = {
      new(id) {
        const el = makeEl("Popover");
        if (id !== undefined) el.id(id);
        return el;
      },
    };
    export const Popup = {
      new(id, trigger) {
        const el = makeEl("Popup");
        if (id !== undefined) el.id(id);
        if (trigger !== undefined) el.trigger(trigger);
        return el;
      },
    };
    export const TextView = {
      html(id, html) {
        const el = makeEl("TextView", { mode: "html", id, text: html });
        if (id !== undefined) el.id(id);
        return el;
      },
      markdown(id, markdown) {
        const el = makeEl("TextView", { mode: "markdown", id, text: markdown });
        if (id !== undefined) el.id(id);
        return el;
      },
    };
    export const Input = { new(state) { return makeEl("Input", { state }); } };
    export const Textarea = { new(state) { return makeEl("Textarea", { state }); } };
    export const Editor = { new(state) { return makeEl("Editor", { state }); } };
    export const InputState = { new(opts) { return makeState("InputState", opts); } };
    export const TextareaState = { new(opts) { return makeState("TextareaState", opts); } };
    export const EditorState = { new(opts) { return makeState("EditorState", opts); } };
    export const ScrollHandle = {
      new() {
        return {
          scrolledTo: [],
          scroll_to_item(index) {
            this.scrolledTo.push(index);
          },
          offset() {
            return { x: 0, y: 0 };
          },
          content_size() {
            return { width: 0, height: 0 };
          },
          viewport_size() {
            return { width: 0, height: 0 };
          },
          release() {
            return true;
          },
        };
      },
    };
  `,
};

if (!globalThis.__HERDR_HOOKS_REGISTERED__) {
  globalThis.__HERDR_HOOKS_REGISTERED__ = true;
  registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === "herdr" || specifier === "gpui-kit" || specifier === "gpui-base") {
        return { shortCircuit: true, url: `herdr-mock://${specifier}` };
      }
      if (specifier === "net" && context?.parentURL?.includes("/herdr/mods/")) {
        return { shortCircuit: true, url: "herdr-mock://net" };
      }
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url in VIRTUAL_MODULES) {
        return {
          shortCircuit: true,
          format: "module",
          source: VIRTUAL_MODULES[url],
        };
      }
      return nextLoad(url, context);
    },
  });
}
