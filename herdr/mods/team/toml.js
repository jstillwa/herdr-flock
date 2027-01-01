// TOML config parser and home-path helpers for the Herdr Team mod.

import { home } from "herdr";

export const DEFAULT_UPGRADE_REPO = "jstillwa/herdr-flock";
const UPGRADE_REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function isValidUpgradeRepo(raw) {
  const clean = String(raw || "").trim();
  if (!UPGRADE_REPO_RE.test(clean)) return false;
  const [owner, name] = clean.split("/", 2);
  if (!owner || !name) return false;
  if (owner === "." || owner === ".." || name === "." || name === "..") return false;
  return !owner.includes("..") && !name.includes("..");
}

export function expandHome(path) {
  if (!path) return "";
  const s = String(path).trim();
  const h = home();
  if (s === "~") return h;
  if (s.startsWith("~/")) return `${h}/${s.slice(2)}`;
  return s;
}

export function defaultConfig() {
  return {
    bd_url: "http://127.0.0.1:8420",
    hub_url: "http://127.0.0.1:8421",
    bd_token_file: "~/.config/herdr-team/bd-token",
    hub_token_file: "~/.config/herdr-team/hub-token",
    default_machine: "local",
    hub_machine: "local",
    default_repo: "",
    worktree_root: "~/.herdr/worktrees",
    worktree_roots: {},
    repos: {},
    repo_main_branches: {},
    agents_dir: "~/.config/herdr-team/agents",
    teams_dir: "~/.config/herdr-team/teams",
    runbooks_dir: "~/.config/herdr-team/runbooks",
    db_path: "~/.local/state/herdr-team/hub.db",
    max_concurrent_runs: 8,
    idle_watchdog_sec: 60,
    working_watchdog_sec: 1800,
    lead_working_watchdog_sec: 14400,
    loop_watchdog_count: 5,
    lead_loop_watchdog_count: 0,
    bead_lease_sec: 300,
    breaker_interrupt_sec: 0,
    breaker_release_sec: 0,
    stall_watchdog_sec: 300,
    stall_auto_interrupt: false,
    protocol_reinject_tokens: 250000,
    protocol_reinject_on_compact: true,
    enforce_capability_groups: false,
    shepherd: {
      enabled: true,
      harness: "pi",
      model: "inception/mercury-3",
      thinking: "",
      machine: "",
      bypass_permissions: false,
      custom_prompt: "",
    },
    summary: {
      enabled: true,
      background_journal: true,
      api_url: "",
      model: "",
      api_key_file: "",
      api_key_env: "",
      auth_provider: "",
      max_turns: 3,
      timeout_sec: 25,
    },
    upgrade: {
      channel: "releases",
      repo: DEFAULT_UPGRADE_REPO,
      auto_check: true,
      check_interval_hours: 6,
    },
  };
}

function decodeBasicEscape(src, idx) {
  const ch = src[idx];
  if (ch === '"') return ['"', idx + 1];
  if (ch === "\\") return ["\\", idx + 1];
  if (ch === "b") return ["\b", idx + 1];
  if (ch === "f") return ["\f", idx + 1];
  if (ch === "n") return ["\n", idx + 1];
  if (ch === "r") return ["\r", idx + 1];
  if (ch === "t") return ["\t", idx + 1];
  if (ch === "u") {
    const hex = src.slice(idx + 1, idx + 5);
    if (/^[0-9a-fA-F]{4}$/.test(hex)) {
      const cp = Number.parseInt(hex, 16);
      if (cp < 0xd800 || cp > 0xdfff) return [String.fromCodePoint(cp), idx + 5];
    }
  }
  if (ch === "U") {
    const hex = src.slice(idx + 1, idx + 9);
    if (/^[0-9a-fA-F]{8}$/.test(hex)) {
      const cp = Number.parseInt(hex, 16);
      if (cp <= 0x10ffff && (cp < 0xd800 || cp > 0xdfff)) return [String.fromCodePoint(cp), idx + 9];
    }
  }
  return [ch, idx + 1];
}

function scanBasicString(src, startIdx) {
  if (src.startsWith('"""', startIdx)) {
    let i = startIdx + 3;
    if (src[i] === "\n") i += 1;
    let out = "";
    while (i < src.length) {
      if (src.startsWith('"""', i)) {
        let quotes = 0;
        while (src[i + quotes] === '"' && quotes < 5) quotes += 1;
        out += '"'.repeat(quotes - 3);
        return { value: out, nextIdx: i + quotes };
      }
      if (src[i] === "\\") {
        let j = i + 1;
        while (j < src.length && (src[j] === " " || src[j] === "\t")) j += 1;
        if (src[j] === "\n") {
          i = j + 1;
          while (i < src.length && (src[i] === " " || src[i] === "\t" || src[i] === "\n")) i += 1;
          continue;
        }
        if (i + 1 < src.length) {
          const [decoded, next] = decodeBasicEscape(src, i + 1);
          out += decoded;
          i = next;
          continue;
        }
        i += 1;
        continue;
      }
      out += src[i];
      i += 1;
    }
    return { value: out, nextIdx: i };
  }
  let i = startIdx + 1;
  let out = "";
  while (i < src.length && src[i] !== "\n") {
    if (src[i] === "\\") {
      if (i + 1 < src.length && src[i + 1] !== "\n") {
        const [decoded, next] = decodeBasicEscape(src, i + 1);
        out += decoded;
        i = next;
        continue;
      }
      i += 1;
      continue;
    }
    if (src[i] === '"') return { value: out, nextIdx: i + 1 };
    out += src[i];
    i += 1;
  }
  return { value: out, nextIdx: i };
}

function scanLiteralString(src, startIdx) {
  if (src.startsWith("'''", startIdx)) {
    let i = startIdx + 3;
    if (src[i] === "\n") i += 1;
    let out = "";
    while (i < src.length) {
      if (src.startsWith("'''", i)) {
        let ticks = 0;
        while (src[i + ticks] === "'" && ticks < 5) ticks += 1;
        out += "'".repeat(ticks - 3);
        return { value: out, nextIdx: i + ticks };
      }
      out += src[i];
      i += 1;
    }
    return { value: out, nextIdx: i };
  }
  let i = startIdx + 1;
  let out = "";
  while (i < src.length && src[i] !== "'" && src[i] !== "\n") {
    out += src[i];
    i += 1;
  }
  if (src[i] === "'") i += 1;
  return { value: out, nextIdx: i };
}

function scanTomlValue(src, startIdx) {
  let i = startIdx;
  while (i < src.length && (src[i] === " " || src[i] === "\t")) i += 1;
  if (i >= src.length || src[i] === "\n" || src[i] === "#") {
    return { value: "", nextIdx: i };
  }
  if (src[i] === '"') return scanBasicString(src, i);
  if (src[i] === "'") return scanLiteralString(src, i);
  if (src[i] === "[" || src[i] === "{") {
    const start = i;
    let depth = 0;
    while (i < src.length) {
      const ch = src[i];
      if (ch === '"') {
        i = scanBasicString(src, i).nextIdx;
      } else if (ch === "'") {
        i = scanLiteralString(src, i).nextIdx;
      } else if (ch === "#") {
        while (i < src.length && src[i] !== "\n") i += 1;
      } else if (ch === "[" || ch === "{") {
        depth += 1;
        i += 1;
      } else if (ch === "]" || ch === "}") {
        depth -= 1;
        i += 1;
        if (depth <= 0) break;
      } else {
        i += 1;
      }
    }
    return { value: src.slice(start, i).trim(), nextIdx: i };
  }
  const start = i;
  while (i < src.length && src[i] !== "\n" && src[i] !== "#") i += 1;
  return { value: src.slice(start, i).trim(), nextIdx: i };
}

export function parseTomlValue(raw) {
  const val = String(raw || "").replace(/\r\n/g, "\n").trim();
  if (!val) return "";
  return scanTomlValue(val, 0).value;
}

export function parseTomlKey(raw) {
  const key = String(raw || "").trim();
  if (key.startsWith('"')) return scanBasicString(key, 0).value;
  if (key.startsWith("'")) return scanLiteralString(key, 0).value;
  return key;
}

function applyRootTomlKey(cfg, key, val, supportedStr) {
  if (key === "max_concurrent_runs") {
    const parsedInt = Number.parseInt(val, 10);
    if (Number.isFinite(parsedInt) && parsedInt >= 1) cfg.max_concurrent_runs = parsedInt;
  } else if (key === "idle_watchdog_sec") {
    if (/^\d+$/.test(val)) {
      const parsedWd = Number.parseInt(val, 10);
      if (Number.isFinite(parsedWd) && parsedWd >= 0 && parsedWd <= 3600) cfg.idle_watchdog_sec = parsedWd;
    }
  } else if (key === "working_watchdog_sec" || key === "lead_working_watchdog_sec") {
    if (/^\d+$/.test(val)) {
      const parsedWwd = Number.parseInt(val, 10);
      if (Number.isFinite(parsedWwd) && parsedWwd >= 0 && parsedWwd <= 86400) cfg[key] = parsedWwd;
    }
  } else if (key === "loop_watchdog_count") {
    if (/^\d+$/.test(val)) {
      const parsedLwc = Number.parseInt(val, 10);
      if (Number.isFinite(parsedLwc) && (parsedLwc === 0 || (parsedLwc >= 2 && parsedLwc <= 100))) {
        cfg.loop_watchdog_count = parsedLwc;
      }
    }
  } else if (key === "lead_loop_watchdog_count") {
    if (/^\d+$/.test(val)) {
      const parsedLlwc = Number.parseInt(val, 10);
      if (Number.isFinite(parsedLlwc) && (parsedLlwc === 0 || (parsedLlwc >= 2 && parsedLlwc <= 500))) {
        cfg.lead_loop_watchdog_count = parsedLlwc;
      }
    }
  } else if (
    key === "bead_lease_sec" ||
    key === "breaker_interrupt_sec" ||
    key === "breaker_release_sec" ||
    key === "stall_watchdog_sec"
  ) {
    // Same range as config.py: 0 disables, otherwise 10..86400 seconds.
    if (/^\d+$/.test(val)) {
      const parsedSec = Number.parseInt(val, 10);
      if (parsedSec === 0 || (parsedSec >= 10 && parsedSec <= 86400)) cfg[key] = parsedSec;
    }
  } else if (key === "stall_auto_interrupt") {
    if (val === "true") cfg.stall_auto_interrupt = true;
    else if (val === "false") cfg.stall_auto_interrupt = false;
  } else if (key === "protocol_reinject_tokens") {
    if (/^\d+$/.test(val)) {
      const parsedTokens = Number.parseInt(val, 10);
      if (Number.isFinite(parsedTokens) && parsedTokens >= 0 && parsedTokens <= 5000000) {
        cfg.protocol_reinject_tokens = parsedTokens;
      }
    }
  } else if (key === "protocol_reinject_on_compact") {
    if (val === "true") cfg.protocol_reinject_on_compact = true;
    else if (val === "false") cfg.protocol_reinject_on_compact = false;
  } else if (key === "enforce_capability_groups") {
    if (val === "true") cfg.enforce_capability_groups = true;
    else if (val === "false") cfg.enforce_capability_groups = false;
  } else if (supportedStr.has(key) && val) {
    cfg[key] = val;
  }
}

function applyTomlSectionKey(cfg, section, key, val) {
  if (section === "worktree_roots") {
    if (val) cfg.worktree_roots[key] = val;
  } else if (section === "repos") {
    if (val) cfg.repos[key] = val;
  } else if (section === "repo_main_branches") {
    if (val) cfg.repo_main_branches[key] = val;
  } else if (section === "shepherd") {
    if (key === "enabled") cfg.shepherd.enabled = val !== "false";
    else if (key === "bypass_permissions") cfg.shepherd.bypass_permissions = val === "true";
    else if (key === "harness" && val) cfg.shepherd.harness = val;
    else if (key === "model" && val) cfg.shepherd.model = val;
    else if (key === "thinking") cfg.shepherd.thinking = val;
    else if (key === "machine") cfg.shepherd.machine = val;
    else if (key === "custom_prompt") cfg.shepherd.custom_prompt = val;
  } else if (section === "summary") {
    if (key === "enabled") cfg.summary.enabled = val !== "false";
    else if (key === "background_journal") cfg.summary.background_journal = val !== "false";
    else if (key === "api_url") cfg.summary.api_url = val;
    else if (key === "model") cfg.summary.model = val;
    else if (key === "api_key_file") cfg.summary.api_key_file = val;
    else if (key === "api_key_env") cfg.summary.api_key_env = val;
    else if (key === "auth_provider") cfg.summary.auth_provider = val;
    else if (key === "max_turns" && /^\d+$/.test(val)) {
      const parsedTurns = Number.parseInt(val, 10);
      if (Number.isFinite(parsedTurns) && parsedTurns >= 1 && parsedTurns <= 10) {
        cfg.summary.max_turns = parsedTurns;
      }
    } else if (key === "timeout_sec" && /^\d+$/.test(val)) {
      const parsedTimeout = Number.parseInt(val, 10);
      if (Number.isFinite(parsedTimeout) && parsedTimeout >= 5 && parsedTimeout <= 120) {
        cfg.summary.timeout_sec = parsedTimeout;
      }
    }
  } else if (section === "upgrade") {
    if (key === "channel" && (val === "releases" || val === "main")) {
      cfg.upgrade.channel = val;
    } else if (key === "repo" && isValidUpgradeRepo(val)) {
      cfg.upgrade.repo = val.trim();
    } else if (key === "auto_check") {
      if (val === "true") cfg.upgrade.auto_check = true;
      else if (val === "false") cfg.upgrade.auto_check = false;
    } else if (key === "check_interval_hours" && /^\d+$/.test(val)) {
      const parsedHours = Number.parseInt(val, 10);
      if (Number.isFinite(parsedHours) && parsedHours >= 1 && parsedHours <= 168) {
        cfg.upgrade.check_interval_hours = parsedHours;
      }
    }
  }
}

export function parseConfigToml(text) {
  const cfg = defaultConfig();
  if (!text) return cfg;
  const supportedStr = new Set([
    "bd_url",
    "hub_url",
    "bd_token_file",
    "hub_token_file",
    "default_machine",
    "hub_machine",
    "default_repo",
    "worktree_root",
    "agents_dir",
    "teams_dir",
    "runbooks_dir",
    "db_path",
  ]);
  const src = String(text).replace(/\r\n/g, "\n");
  let i = 0;
  let section = "";
  while (i < src.length) {
    while (i < src.length && (src[i] === " " || src[i] === "\t" || src[i] === "\n")) i += 1;
    if (i >= src.length) break;
    if (src[i] === "#") {
      while (i < src.length && src[i] !== "\n") i += 1;
      continue;
    }
    if (src[i] === "[") {
      const isArray = src.startsWith("[[", i);
      i += isArray ? 2 : 1;
      const hdrStart = i;
      let hdrEnd = -1;
      while (i < src.length && src[i] !== "\n") {
        if (src[i] === '"') {
          i = scanBasicString(src, i).nextIdx;
        } else if (src[i] === "'") {
          i = scanLiteralString(src, i).nextIdx;
        } else if (src[i] === "]") {
          if (isArray) {
            if (src.startsWith("]]", i)) {
              hdrEnd = i;
              i += 2;
              break;
            }
            i += 1;
          } else {
            hdrEnd = i;
            i += 1;
            break;
          }
        } else {
          i += 1;
        }
      }
      if (hdrEnd >= 0) {
        const parsedHdr = parseTomlKey(src.slice(hdrStart, hdrEnd).trim());
        if (parsedHdr) {
          section = isArray ? `[[${parsedHdr}]]` : parsedHdr;
        }
      }
      while (i < src.length && src[i] !== "\n") i += 1;
      continue;
    }

    const keyStart = i;
    let eqIdx = -1;
    while (i < src.length && src[i] !== "\n") {
      if (src[i] === '"') {
        i = scanBasicString(src, i).nextIdx;
      } else if (src[i] === "'") {
        i = scanLiteralString(src, i).nextIdx;
      } else if (src[i] === "#") {
        break;
      } else if (src[i] === "=") {
        eqIdx = i;
        i += 1;
        break;
      } else {
        i += 1;
      }
    }
    if (eqIdx < 0) {
      while (i < src.length && src[i] !== "\n") i += 1;
      continue;
    }
    const key = parseTomlKey(src.slice(keyStart, eqIdx));
    const { value: val, nextIdx } = scanTomlValue(src, i);
    i = nextIdx;
    while (i < src.length && src[i] !== "\n") i += 1;
    if (!key) continue;

    if (!section) {
      applyRootTomlKey(cfg, key, val, supportedStr);
    } else {
      applyTomlSectionKey(cfg, section, key, val);
    }
  }
  return cfg;
}
