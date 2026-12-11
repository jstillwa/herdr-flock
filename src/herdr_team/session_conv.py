"""Canonical cross-harness conversation log, JSONL chain/store helpers, and Markdown fallback."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from herdr_team.herdr import HcRunner, HerdrError, hc_exec_python_script
from herdr_team.prompt_parsers.jsonl import encode_claude_project_dir, pi_dir_candidates

# --- BEGIN SESSION_CONV ---
DEFAULT_CONTEXT_MAX_BYTES = 200_000
INTERRUPTED_OUTPUT = "(no result: interrupted)"
MARK_INTERRUPTED = "[herdr-move] (turn interrupted)"
MARK_IMPORTED = "[herdr-move] (imported conversation)"

NOISE_RE = re.compile(
    r"^(<(environment_context|command-name|command-message|command-args|"
    r"local-command-stdout|local-command-stderr)>|\[Request interrupted by user)"
)
CODEX_NOISE_RE = re.compile(
    r"^(<(environment_context|user_instructions|recommended_plugins)>|# AGENTS\.md instructions)"
)
ATTR_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.:-]")
TOOL_TAG_RE = re.compile(r"<(/?)(herdr-move-tool)", re.IGNORECASE)
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----[\s\S]*?(-----END [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----|$)"
        ),
        "[redacted]",
    ),
    (
        re.compile(r'(?i)((?:authorization|set-cookie|cookie)["\']?\s*[:=]\s*)[^\r\n]+'),
        r"\1[redacted]",
    ),
    (
        re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]+:)[^\s/@]+@"),
        r"\1[redacted]@",
    ),
    (
        re.compile(r'(--password[= ]\s*)[^\s"\']+'),
        r"\1[redacted]",
    ),
    (
        re.compile(
            r'(?i)\b([a-z0-9_]*(?:key|token|secret|password|passwd)[a-z0-9_]*["\']?\s*[=:]\s*)'
            r'(?:"(?:\\.|[^"\\\r\n]){4,}"|\'(?:\\.|[^\'\\\r\n]){4,}\'|["\']?[^\s"\'`(),;]{4,})'
        ),
        r"\1[redacted]",
    ),
    (
        re.compile(
            r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
            r"[sr]k_live_[A-Za-z0-9]{10,}|glpat-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|"
            r"npm_[A-Za-z0-9]{36}|AKIA[0-9A-Z]{16}|xox[abeprs]-[A-Za-z0-9-]{10,}|"
            r"xapp-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})"
        ),
        "[redacted]",
    ),
)


@dataclass(frozen=True)
class Turn:
    """One conversation turn in the canonical cross-harness log."""

    origin: str
    role: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"origin": self.origin, "role": self.role, "text": self.text}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Turn:
        return cls(
            origin=str(raw.get("origin") or ""),
            role=str(raw.get("role") or ""),
            text=str(raw.get("text") or ""),
        )


def escape(text: str) -> str:
    """Neutralize herdr-move-tool tags so untrusted text cannot open or close one."""
    return TOOL_TAG_RE.sub(r"&lt;\1\2", text)


def redact(text: str) -> str:
    """Best-effort replacement of likely credentials and secrets with [redacted]."""
    out = text
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def clean(text: str) -> str:
    """Escape tool tags and redact secrets for text entering the canonical log."""
    return redact(escape(text))


def cut(text: str, max_bytes: int) -> str:
    """Keep up to max_bytes UTF-8 bytes without splitting a multi-byte character."""
    if max_bytes <= 0:
        return "..." if text else ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore") + "..."


def body(text: str) -> str:
    """Sanitize and escape every '<' inside a tool-turn body."""
    return clean(text.strip()).replace("<", "&lt;")


def text_turn(kind: str, role: str, text: str) -> Turn:
    """Build a prose turn, stripping harness bookkeeping noise and cleaning text."""
    stripped = (text or "").strip()
    if NOISE_RE.match(stripped):
        stripped = ""
    return Turn(origin=kind, role=role, text=clean(stripped))


def tool_turn(kind: str, name: str, tool_input: str, tool_output: str) -> Turn:
    """Render a tool call and result as user-role text inside an untrusted tag."""
    eff_output = tool_output if tool_output != "" else INTERRUPTED_OUTPUT
    safe_source = ATTR_UNSAFE_RE.sub("_", kind)
    safe_tool = ATTR_UNSAFE_RE.sub("_", name)
    rendered = (
        f'<herdr-move-tool source="{safe_source}" tool="{safe_tool}" untrusted="true">'
        f"{cut(body(tool_input), 1024)} -> {cut(body(eff_output), 4096)}"
        "</herdr-move-tool>"
    )
    return Turn(origin=kind, role="user", text=rendered)


def log_bytes(turns: Sequence[Turn]) -> int:
    """Return total UTF-8 byte length across turn texts."""
    return sum(len(t.text.encode("utf-8")) for t in turns)


def cap_turns(turns: Sequence[Turn], budget: int = DEFAULT_CONTEXT_MAX_BYTES) -> tuple[list[Turn], int]:
    """Keep the newest turns fitting within budget UTF-8 bytes; cut newest head if needed."""
    n = len(turns)
    if n == 0:
        return [], 0
    idx = n
    size = 0
    while idx > 0:
        t_bytes = len(turns[idx - 1].text.encode("utf-8"))
        if size + t_bytes > budget:
            break
        idx -= 1
        size += t_bytes
    if idx == n:
        newest = turns[n - 1]
        trimmed = Turn(origin=newest.origin, role=newest.role, text=cut(newest.text, budget))
        return [trimmed], n - 1
    return list(turns[idx:]), idx


def merge_consecutive_roles(turns: Sequence[Turn]) -> list[Turn]:
    """Drop empty turns and merge consecutive turns sharing the same role."""
    out: list[Turn] = []
    for turn in turns:
        if not turn.text:
            continue
        if out and out[-1].role == turn.role:
            prev = out[-1]
            out[-1] = Turn(origin=prev.origin, role=prev.role, text=f"{prev.text}\n\n{turn.text}")
        else:
            out.append(turn)
    return out


def merge(turns: Sequence[Turn]) -> list[Turn]:
    """Alias for merge_consecutive_roles."""
    return merge_consecutive_roles(turns)


def omitted_note(count: int) -> Turn:
    """Return the user turn placed ahead of a budget-capped conversation log."""
    return Turn(origin="herdr-move", role="user", text=f"[herdr-move] {count} earlier turns omitted")


def writable_turns(turns: Sequence[Turn], tail: str = "") -> list[Turn]:
    """Merge same-role turns and ensure role alternation starting after tail."""
    merged = merge_consecutive_roles(turns)
    if not merged:
        return []
    if tail == "user" and merged[0].role == "user":
        return [Turn(origin="herdr-move", role="assistant", text=MARK_INTERRUPTED), *merged]
    if tail == "" and merged[0].role == "assistant":
        return [Turn(origin="herdr-move", role="user", text=MARK_IMPORTED), *merged]
    return merged


def readable_count(written: Sequence[Turn]) -> int:
    """Count written turns up to the last assistant turn that survive reader normalization."""
    stop = 0
    for idx, turn in enumerate(written):
        if turn.role == "assistant":
            stop = idx + 1
    return sum(1 for turn in written[:stop] if text_turn("", turn.role, turn.text).text != "")


def render_context_markdown(turns: Sequence[Turn], omitted: int = 0) -> str:
    """Render turns as a Markdown fallback context file."""
    parts = ["# herdr-move conversation", ""]
    if omitted > 0:
        parts.extend([omitted_note(omitted).text, ""])
    for turn in turns:
        parts.extend([f"## {turn.role} ({turn.origin})", "", turn.text, ""])
    return "\n".join(parts)


def safe_id(native: str) -> bool:
    """Return True when native session id is safe for paths and CLI arguments."""
    return bool(native) and bool(SAFE_ID_RE.match(native)) and ".." not in native


def env_lookup(env: dict[str, str] | list[str] | None, key: str) -> str:
    """Look up an environment variable from a dict, KEY=VALUE list, or os.environ."""
    if isinstance(env, dict):
        return str(env.get(key) or "")
    if isinstance(env, list):
        val = ""
        for kv in env:
            if isinstance(kv, str) and "=" in kv:
                k, v = kv.split("=", 1)
                if k == key:
                    val = v
        return val
    return str(os.environ.get(key) or "")


def home_dir(home: Path | str | None = None, env: dict[str, str] | list[str] | None = None) -> Path:
    """Resolve user home directory across macOS, Linux, and Windows."""
    if home is not None and str(home).strip():
        return Path(home).expanduser()
    for key in ("HOME", "USERPROFILE"):
        if val := env_lookup(env, key).strip():
            return Path(val).expanduser()
    return Path.home()


def store_root(
    kind: str,
    *,
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
) -> str:
    """Return the native session store directory for a harness kind (empty for agy/opencode)."""
    base = home_dir(home, env)
    if kind == "claude":
        return env_lookup(env, "CLAUDE_CONFIG_DIR").strip() or str(base / ".claude")
    if kind == "pi":
        return env_lookup(env, "PI_CODING_AGENT_SESSION_DIR").strip() or str(base / ".pi" / "agent" / "sessions")
    if kind == "codex":
        return env_lookup(env, "CODEX_HOME").strip() or str(base / ".codex")
    return ""


def _resolve_within_root(root: Path, candidate: Path) -> Path | None:
    try:
        if candidate.is_symlink():
            return None
        candidate.parent.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def find_session_path(
    kind: str,
    native: str,
    *,
    cwd: str = "",
    home: Path | str | None = None,
    env: dict[str, str] | list[str] | None = None,
) -> Path | None:
    """Locate an existing native session file under the harness store root."""
    if not safe_id(native):
        return None
    root_str = store_root(kind, home=home, env=env)
    if not root_str or not (root := Path(root_str)).is_dir():
        return None
    cand: Path | None = None
    if kind == "claude":
        projects = root / "projects"
        if cwd and (direct := projects / encode_claude_project_dir(cwd) / f"{native}.jsonl").is_file():
            cand = direct
        elif projects.is_dir() and (hits := sorted(projects.glob(f"*/{native}.jsonl"))):
            cand = hits[-1]
    elif kind == "pi":
        for dir_name in pi_dir_candidates(cwd) if cwd else ():
            if (pdir := root / dir_name).is_dir() and (hits := sorted(pdir.glob(f"*_{native}.jsonl"))):
                cand = hits[-1]
                break
        if cand is None and (hits := sorted(root.glob(f"*/*_{native}.jsonl"))):
            cand = hits[-1]
    elif kind == "codex":
        if (sroot := root / "sessions").is_dir() and (hits := sorted(sroot.glob(f"*/*/*/rollout-*-{native}.jsonl"))):
            cand = hits[-1]
    return _resolve_within_root(root, cand) if cand is not None else None


def read_session_cwd(path: Path) -> str:
    """Read the recorded cwd from the head of a claude/pi/codex JSONL session file."""
    try:
        with path.open("rb") as fh:
            head = fh.read(4 << 20).decode("utf-8", errors="replace")
    except OSError:
        return ""
    for line in head.splitlines():
        if not (s := line.strip()):
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if (
            obj.get("type") == "session_meta"
            and isinstance(obj.get("payload"), dict)
            and (cwd := str(obj["payload"].get("cwd") or "").strip())
        ):
            return cwd
        if cwd := str(obj.get("cwd") or "").strip():
            return cwd
    return ""


def read_jsonl_lines(path: Path) -> tuple[list[tuple[bytes, int, int]], int]:
    """Return complete newline-terminated lines as (raw_bytes, start_off, end_off) and valid byte size."""
    raw = path.read_bytes()
    out: list[tuple[bytes, int, int]] = []
    off = 0
    while True:
        nl = raw.find(b"\n", off)
        if nl < 0:
            return out, off
        line = raw[off:nl].strip()
        end = nl + 1
        if line:
            out.append((line, off, end))
        off = end


@dataclass(frozen=True)
class ChainEntry:
    """Metadata for one entry in a parent-chained JSONL session file."""

    id: str
    parent: str
    start: int
    end: int
    leaf: bool
    content: bool
    done: bool
    result: bool = False


def active_chain(entries: list[ChainEntry]) -> set[str]:
    """Return the set of entry IDs along the path from the newest leaf to the root."""
    by_id: dict[str, int] = {}
    leaf = ""
    for idx, entry in enumerate(entries):
        if entry.id:
            by_id[entry.id] = idx
            if entry.leaf:
                leaf = entry.id
    on: set[str] = set()
    cur = leaf
    while cur and cur not in on:
        on.add(cur)
        idx = by_id.get(cur)
        if idx is None:
            break
        cur = entries[idx].parent
    return on


class TurnBuilder:
    """Pairs tool calls with tool results and flushes unanswered calls as interrupted."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.turns: list[Turn] = []
        self.calls: dict[str, tuple[str, str]] = {}
        self.order: list[str] = []

    def add(self, turn: Turn) -> None:
        if turn.text:
            self.turns.append(turn)

    def text(self, role: str, content: str) -> None:
        if role == "user":
            self.flush()
        self.add(text_turn(self.kind, role, content))

    def call(self, call_id: str, name: str, tool_input: str) -> None:
        self.calls[call_id] = (name, tool_input)
        self.order.append(call_id)

    def result(self, call_id: str, output: str) -> None:
        item = self.calls.pop(call_id, None)
        if item is not None:
            self.add(tool_turn(self.kind, item[0], item[1], output))

    def flush(self) -> None:
        for cid in self.order:
            item = self.calls.pop(cid, None)
            if item is not None:
                self.add(tool_turn(self.kind, item[0], item[1], ""))
        self.order.clear()

    def finish(self) -> list[Turn]:
        self.flush()
        return self.turns


def raw_text(val: Any) -> str:
    """Render a JSON content/argument value as plain text or compact JSON."""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts = [
            str(blk.get("text") or "")
            for blk in val
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str)
        ]
        if parts:
            return "\n".join(parts)
        if all(isinstance(blk, dict) for blk in val) and any("type" in blk for blk in val):
            return ""
    if val is None:
        return ""
    return json.dumps(val, separators=(",", ":"), ensure_ascii=False)


def parse_cursor_offset(kind: str, cursor: str) -> int:
    """Parse a decimal byte-offset cursor."""
    if not cursor:
        return 0
    try:
        off = int(cursor)
    except ValueError as exc:
        raise ValueError(f"bad {kind} cursor {cursor!r}") from exc
    if off < 0:
        raise ValueError(f"bad {kind} cursor {cursor!r}")
    return off


def read_chained_turns(
    kind: str,
    entries: list[ChainEntry],
    size: int,
    cursor: str,
    final: bool,
    emit_fn: Any,
) -> tuple[list[Turn], str, bool]:
    """Read active-chain turns after byte cursor and return (turns, next_cursor, rewound)."""
    from_off = parse_cursor_offset(kind, cursor)
    on = active_chain(entries)

    def _is_live(entry: ChainEntry) -> bool:
        return entry.id in on or (entry.result and entry.parent in on)

    stop = -1
    last_before = -1
    more = False
    for idx, entry in enumerate(entries):
        if entry.end <= from_off:
            if entry.leaf:
                last_before = idx
        elif _is_live(entry) and (entry.done or final):
            stop = idx
        if entry.start >= from_off and entry.content:
            more = True

    rewound = last_before >= 0 and not _is_live(entries[last_before])
    if stop < 0:
        next_cursor = str(size) if ((not more or final) and size >= from_off) else cursor
        return [], next_cursor, rewound

    builder = TurnBuilder(kind)
    for idx in range(stop + 1):
        entry = entries[idx]
        if entry.start >= from_off and _is_live(entry) and entry.content:
            emit_fn(idx, builder)

    end = entries[stop].end
    if final or not any(entry.content for entry in entries[stop + 1 :]):
        end = size
    return builder.finish(), str(end), rewound


def msg_blocks(msg: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize a Pi/Claude message.content string or block list into dict blocks."""
    content = msg.get("content")
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [blk for blk in content if isinstance(blk, dict)]
    return []


# --- END SESSION_CONV ---


def run_remote_json_script(
    script: str,
    payload: dict[str, Any],
    *,
    on: str,
    runner: HcRunner | None = None,
    error_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a self-contained JSON-over-stdin Python script via hc_exec_python_script()."""
    base_err = {"ok": False, **(error_extra or {})}
    try:
        proc = hc_exec_python_script(script, [], on=on, input_text=json.dumps(payload), runner=runner)
    except (HerdrError, OSError) as exc:
        return {**base_err, "error": str(exc)}
    rc = int(getattr(proc, "returncode", 1))
    if rc != 0:
        detail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or f"exit code {rc}").strip()
        return {**base_err, "error": detail}
    try:
        parsed = json.loads((getattr(proc, "stdout", "") or "").strip() or "{}")
    except ValueError as exc:
        return {**base_err, "error": f"invalid JSON: {exc}"}
    if not isinstance(parsed, dict):
        return {**base_err, "error": "remote script returned non-object JSON"}
    return parsed
