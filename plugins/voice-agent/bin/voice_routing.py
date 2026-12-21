#!/usr/bin/env python3
"""Wake-phrase normalization and deterministic roster-aware voice routing (pure stdlib)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence

CONFIDENCE_THRESHOLD = 0.72
DEFAULT_WAKE_PHRASE = "hey herdr"

_VALID_ACTIONS = frozenset({"send", "select", "focus"})

# Active UI callsign pool plus standard NATO aliases used to detect unmatched targets.
CALLSIGN_POOL_WORDS: frozenset[str] = frozenset(
    {
        "alpha",
        "alfa",
        "bravo",
        "charlie",
        "delta",
        "echo",
        "fox",
        "foxtrot",
        "golf",
        "hotel",
        "india",
        "juliet",
        "juliett",
        "kilo",
        "lima",
        "metro",
        "mike",
        "nova",
        "november",
        "oscar",
        "papa",
        "quebec",
        "romeo",
        "sierra",
        "tango",
        "uniform",
        "victor",
        "whiskey",
        "whisky",
        "xray",
        "yankee",
        "zulu",
    }
)

# Common short words/acronyms that should not trigger false unmatched refusals
# when they appear without an explicit routing cue (e.g. "UI looks broken").
_COMMON_UPPER_WORDS: frozenset[str] = (
    frozenset({"OK", "HI", "NO", "GO", "DO", "IF", "SO", "UP", "MY", "ME", "WE", "US", "HE", "IN", "ON", "AT", "IT"})
    | frozenset({"IS", "TO", "OF", "OR", "AN", "AS", "BY", "AM", "PM", "OH", "PR", "CI", "CD", "UI", "UX", "AI", "ML"})
    | frozenset({"DB", "OS", "JS", "TS", "PY", "SH", "VS", "IO", "FS", "IP", "ID", "VM", "QA", "DI", "BG", "FG", "CLI"})
    | frozenset(
        {"API", "URL", "SQL", "CSS", "SSH", "TLS", "DNS", "ENV", "RAM", "CPU", "GPU", "PDF", "CSV", "SVG", "PNG"}
    )
    | frozenset(
        {"JPG", "WAV", "MP3", "TTS", "STT", "VAD", "AGC", "KWS", "LOG", "RUN", "FIX", "ADD", "GET", "SET", "PUT"}
    )
    | frozenset(
        {"DEL", "ALL", "NEW", "OLD", "YES", "NOT", "AND", "FOR", "THE", "WHY", "HOW", "WHO", "MCP", "LLM", "JWT"}
    )
    | frozenset(
        {"SDK", "DOM", "NPM", "AWS", "GCP", "PID", "EOF", "AST", "ORM", "CDN", "VPC", "IAM", "SLO", "SLA", "CVE"}
    )
    | frozenset(
        {"XSS", "RPC", "XML", "SSL", "TCP", "UDP", "USB", "IDE", "GIT", "SSO", "MFA", "NVM", "NPX", "PIP", "PKG"}
    )
    | frozenset(
        {"BIN", "SRC", "LIB", "DOC", "CFG", "DEV", "OPS", "SRE", "E2E", "DTO", "DAO", "SSD", "HDD", "LAN", "WAN"}
    )
    | frozenset({"VPN", "UTF", "HTML", "JSON", "HTTP", "YAML", "TOML", "UUID", "REST", "GRPC", "DIFF", "TEST", "RBAC"})
    | frozenset({"CORS", "CSRF", "CRUD", "REPL", "LINT", "WARN", "INFO", "TODO", "CRLF", "PNPM", "ANSI", "UNIX"})
)

_NON_TARGET_STOPWORDS: frozenset[str] = (
    frozenset({"a", "all", "an", "any", "are", "be", "can", "do", "everyone", "has", "her", "here", "him", "his"})
    | frozenset({"how", "is", "it", "its", "me", "my", "now", "on", "one", "our", "out", "please", "some", "someone"})
    | frozenset(
        {"status", "test", "tests", "that", "the", "their", "them", "there", "this", "those", "up", "us", "was"}
    )
    | frozenset({"we", "what", "which", "who", "you", "your"})
)

_NON_TARGET_NOUNS: frozenset[str] = (
    frozenset({"bar", "border", "branch", "bug", "button", "cache", "color", "config", "count", "crash", "dialog"})
    | frozenset({"diff", "distinct", "error", "event", "field", "focus", "font", "footer", "form", "frame", "grid"})
    | frozenset({"handler", "header", "height", "input", "layout", "list", "loop", "manager", "menu", "modal", "mode"})
    | frozenset({"output", "pane", "panel", "pool", "popup", "process", "prompt", "queue", "resize", "ring", "scroll"})
    | frozenset({"service", "sidebar", "size", "state", "style", "tab", "table", "text", "thread", "title", "toolbar"})
    | frozenset({"users", "view", "width", "window", "worker"})
)

_WAKE_PREFIX_HEADS: frozenset[str] = frozenset({"hey", "ok", "okay", "hi", "yo"})
_DISTINCTIVE_WAKE_TAILS: frozenset[str] = frozenset({"herdr", "herder", "jarvis"})

_TRIM_PUNCT = " \t\r\n.,:;!?\"'()[]-"
_CTRL_WS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_LEAD_PUNCT_RE = re.compile(r"^[\s,.:;!?-]+")
_SPACED_LETTERS_RE = re.compile(r"^([A-Za-z](?:[\s.\-]+[A-Za-z]){1,5})(?=[\s,.:;!?-]|$)")
_CUE_PREFIX_RE = re.compile(
    r"^(?:[\"'(\[\s]*)"
    r"(switch\s+to|focus|show|select|target|tell|to|window|agent)"
    r"(?:\s+(?:window|agent))?"
    r"\s+",
    flags=re.IGNORECASE,
)


def expand_wake_phrases(raw_phrase: str | None) -> list[str]:
    """Split comma/newline wake phrases and add phonetic aliases (herdr/herder, ok/okay)."""
    raw = (raw_phrase or "").strip() or DEFAULT_WAKE_PHRASE
    out: list[str] = []
    seen: set[str] = set()

    def add(item: str) -> None:
        cleaned = re.sub(r"[^A-Za-z0-9'\s]+", " ", item)
        cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    def add_variants(base: str) -> None:
        candidates = [base]
        if re.search(r"\bherdr\b", base, flags=re.IGNORECASE):
            candidates.insert(0, re.sub(r"\bherdr\b", "herder", base, flags=re.IGNORECASE))
        for cand in candidates:
            if re.match(r"^ok\b", cand, flags=re.IGNORECASE):
                okay_cand = re.sub(r"^ok\b", "okay", cand, flags=re.IGNORECASE)
                add(okay_cand)
                add(cand)
            elif re.match(r"^okay\b", cand, flags=re.IGNORECASE):
                ok_cand = re.sub(r"^okay\b", "ok", cand, flags=re.IGNORECASE)
                add(cand)
                add(ok_cand)
            else:
                add(cand)

    for part in re.split(r"[,;\n]+", raw):
        base = part.strip()
        if not base:
            continue
        add_variants(base)

    return out or ["hey herder", "hey herdr"]


def strip_wake_prefix(text: str, phrases: Sequence[str]) -> str:
    """Strip a leading wake phrase (or clipped wake-word tail from pre-roll)."""
    s = (text or "").strip()
    if not s:
        return ""
    expanded: list[str] = []
    for p in phrases:
        expanded.extend(expand_wake_phrases(p))
    unique = sorted(set(expanded), key=len, reverse=True)
    for phrase in unique:
        words = [re.escape(w) for w in phrase.split() if w]
        if not words:
            continue
        pat = r"^(?:[\"'(\[\s]*)" + r"[\s,.:;-]+".join(words) + r"(?:[\s,.:;!?-]+|$)"
        m = re.match(pat, s, flags=re.IGNORECASE)
        if m:
            return s[m.end() :].strip()
    # Handle 400ms pre-roll clipping the leading "hey"/"ok" of a multi-word wake phrase.
    clipped_tails: set[str] = set()
    for phrase in unique:
        parts = phrase.split()
        if len(parts) >= 2 and parts[0] in _WAKE_PREFIX_HEADS and len(parts[-1]) >= 4:
            clipped_tails.add(parts[-1])
    for tail in sorted(clipped_tails, key=len, reverse=True):
        sep = r"(?:[\s,.:;!?-]+|$)" if tail in _DISTINCTIVE_WAKE_TAILS else r"(?:\s*[,.:;!?-]+|$)"
        m = re.match(r"^(?:[\"'(\[\s]*)" + re.escape(tail) + sep, s, flags=re.IGNORECASE)
        if m:
            return s[m.end() :].strip()
    return s


def _sanitize_label(val: object, max_len: int = 48) -> str:
    if not isinstance(val, str):
        return ""
    cleaned = _CTRL_WS_RE.sub(" ", val).strip()
    return cleaned[:max_len]


def normalize_code_key(text: str | None) -> str:
    """Normalize a callsign for exact lookup (strips case, dots, hyphens, and spaces)."""
    if not isinstance(text, str):
        return ""
    raw = text.strip().strip(_TRIM_PUNCT)
    if not raw:
        return ""
    return re.sub(r"[.\-\s]+", "", raw).lower()


def load_roster(path: str) -> dict | None:
    """Load roster.json if present and valid with at least one agent entry."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    agents = data.get("agents")
    if not isinstance(agents, list):
        return None
    valid_agents = [
        a
        for a in agents
        if isinstance(a, dict)
        and isinstance(a.get("address"), str)
        and a["address"].strip()
        and isinstance(a.get("code"), str)
        and a["code"].strip()
    ]
    if not valid_agents:
        return None
    return {
        "updated_at": data.get("updated_at"),
        "default_target": data.get("default_target") if isinstance(data.get("default_target"), str) else None,
        "agents": valid_agents,
    }


def has_active_roster(roster: dict | None) -> bool:
    if not isinstance(roster, dict):
        return False
    agents = roster.get("agents")
    return isinstance(agents, list) and any(
        isinstance(a, dict) and str(a.get("address") or "").strip() and str(a.get("code") or "").strip() for a in agents
    )


def build_roster_index(roster: dict | None) -> dict[str, dict]:
    """Return mapping of normalized callsign -> sanitized roster agent record."""
    if not isinstance(roster, dict):
        return {}
    agents = roster.get("agents")
    if not isinstance(agents, list):
        return {}
    index: dict[str, dict] = {}
    for entry in agents:
        if not isinstance(entry, dict):
            continue
        address = str(entry.get("address") or "").strip()
        code = str(entry.get("code") or "").strip()
        if not address or not code:
            continue
        key = normalize_code_key(code)
        if key and key not in index:
            index[key] = {
                "address": address,
                "code": code,
                "space_name": _sanitize_label(entry.get("space_name")),
                "tab_name": _sanitize_label(entry.get("tab_name"), 24),
                "program": _sanitize_label(entry.get("program"), 32),
            }
    return index


def lookup_roster_agent(roster: dict | None, candidate: str | None) -> dict | None:
    """Strictly resolve a callsign against active roster entries only."""
    key = normalize_code_key(candidate)
    if not key:
        return None
    return build_roster_index(roster).get(key)


def format_roster_prompt_table(roster: dict | None) -> str:
    """Format a compact, prompt-injection-safe roster list for Gemini STT."""
    index = build_roster_index(roster)
    if not index:
        return "(none)"
    lines = []
    for agent in index.values():
        code = _sanitize_label(agent["code"], 24)
        space = agent["space_name"] or "unknown"
        lines.append(f"- {code} (space: {space})")
    return "\n".join(lines)


def extract_json_object(raw: str) -> dict | None:
    """Parse strict JSON or fenced/embedded JSON object from model output."""
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def make_route_result(
    route_status: str,
    action: str,
    text: str,
    raw_text: str,
    *,
    target_address: str | None = None,
    target_code: str | None = None,
    target_heard: str | None = None,
    confidence: float = 1.0,
) -> dict:
    clean_action = action if action in _VALID_ACTIONS else "send"
    return {
        "text": text,
        "raw_text": raw_text,
        "route_status": route_status,
        "action": clean_action,
        "target_address": target_address,
        "target_code": target_code,
        "target_heard": target_heard,
        "confidence": round(max(0.0, min(1.0, float(confidence))), 3),
    }


def default_route_result(raw_text: str, wake_phrases: Sequence[str] = ()) -> dict:
    raw = (raw_text or "").strip()
    cleaned = strip_wake_prefix(raw, wake_phrases) if wake_phrases else raw
    return make_route_result("default", "send", cleaned, raw, confidence=1.0)


def _strip_command_lead(rest: str, allow_and: bool = False, allow_to: bool = False) -> str:
    s = _LEAD_PUNCT_RE.sub("", rest or "").strip()
    if allow_and:
        s = re.sub(r"^(?:and|then)\s+", "", s, flags=re.IGNORECASE).strip()
    if allow_to:
        s = re.sub(r"^to\s+", "", s, flags=re.IGNORECASE).strip()
    return s


def _is_pool_word(token: str) -> bool:
    norm = re.sub(r"[^a-z]", "", (token or "").lower())
    return norm in CALLSIGN_POOL_WORDS


def _is_acronym_token(raw_tok: str) -> bool:
    tok = raw_tok.strip(_TRIM_PUNCT)
    if not tok:
        return False
    if re.fullmatch(r"(?:[A-Za-z]\.){2,4}", tok):
        letters = tok.replace(".", "").upper()
        return letters not in _COMMON_UPPER_WORDS
    if re.fullmatch(r"[A-Z]{2,4}", tok):
        return tok not in _COMMON_UPPER_WORDS
    return False


def _match_spaced_letters(text: str) -> tuple[str, str, str] | None:
    """Return (raw_span, collapsed_upper, remainder) if text starts with spaced/dotted letters."""
    m = _SPACED_LETTERS_RE.match(text)
    if not m:
        return None
    span = m.group(1)
    # Ignore spaced tokens separated purely by hyphens only if they aren't single letters
    letters = re.findall(r"[A-Za-z]", span)
    if not (2 <= len(letters) <= 6):
        return None
    collapsed = "".join(letters).upper()
    remainder = text[m.end() :]
    return span, collapsed, remainder


def _match_active_leading(stripped: str, index: dict[str, dict]) -> tuple[dict, str] | None:
    # Check multi-word and hyphenated active callsigns first (e.g. "Alpha 2", "Dev-1"), longest first.
    candidates = sorted(index.items(), key=lambda item: len(item[1]["code"]), reverse=True)
    for _key, agent in candidates:
        words = [re.escape(w) for w in re.split(r"[\s\-]+", agent["code"]) if w]
        if not words:
            continue
        pat = r"^(?:[\"'(\[\s]*)" + r"[\s,.:;-]+".join(words) + r"(?=$|[\s,.:;!?-]+)"
        m = re.match(pat, stripped, flags=re.IGNORECASE)
        if m:
            rest = _strip_command_lead(stripped[m.end() :])
            return agent, rest

    spaced = _match_spaced_letters(stripped)
    if spaced:
        _span, collapsed, remainder = spaced
        agent = index.get(collapsed.lower())
        if agent is not None:
            return agent, _strip_command_lead(remainder)
    return None


def _parse_cue_route(stripped: str, raw_text: str, index: dict[str, dict]) -> tuple[dict, str] | None:
    m = _CUE_PREFIX_RE.match(stripped)
    if not m:
        return None
    cue = re.sub(r"\s+", " ", m.group(1).lower())
    explicit_entity = bool(re.search(r"\b(?:window|agent)\s+$", m.group(0), flags=re.IGNORECASE))
    after = stripped[m.end() :].strip()
    if not after:
        return None

    matched = _match_active_leading(after, index)
    if matched is not None:
        agent, rest = matched
        if cue in ("focus", "show", "switch to"):
            cmd = _strip_command_lead(rest, allow_and=True)
            return (
                make_route_result(
                    "matched",
                    "focus",
                    cmd,
                    raw_text,
                    target_address=agent["address"],
                    target_code=agent["code"],
                    target_heard=agent["code"],
                    confidence=0.92,
                ),
                "explicit_cue",
            )
        if cue in ("select", "target"):
            cmd = _strip_command_lead(rest, allow_and=True)
            act = "send" if cmd else "select"
            return (
                make_route_result(
                    "matched",
                    act,
                    cmd,
                    raw_text,
                    target_address=agent["address"],
                    target_code=agent["code"],
                    target_heard=agent["code"],
                    confidence=0.92,
                ),
                "explicit_cue",
            )
        if cue in ("tell", "to", "window", "agent"):
            cmd = _strip_command_lead(rest, allow_to=(cue == "tell"))
            act = "send" if cmd else "select"
            return (
                make_route_result(
                    "matched",
                    act,
                    cmd,
                    raw_text,
                    target_address=agent["address"],
                    target_code=agent["code"],
                    target_heard=agent["code"],
                    confidence=0.9,
                ),
                "explicit_cue",
            )

    # No active roster match after cue: decide if this is an attempted unknown target.
    spaced = _match_spaced_letters(after)
    if spaced:
        span, collapsed, _rem = spaced
        is_clear_acronym = len(collapsed) >= 3 or span.isupper() or "." in span
        if is_clear_acronym and collapsed not in _COMMON_UPPER_WORDS:
            act = (
                "focus"
                if cue in ("focus", "show", "switch to")
                else ("select" if cue in ("select", "target") else "send")
            )
            return (
                make_route_result(
                    "unmatched",
                    act,
                    "",
                    raw_text,
                    target_heard=span.strip(),
                    confidence=0.35,
                ),
                "spaced_acronym",
            )

    tok_m = re.match(r"^([^\s,.:;!?]+)(\s*[,.:;!?]+|\s+|$)", after)
    if not tok_m:
        return None
    tok = tok_m.group(1).strip(_TRIM_PUNCT)
    if not tok:
        return None
    tok_sep = tok_m.group(2)
    tok_l = tok.lower()
    has_punct_sep = any(c in tok_sep for c in ",.:;!?") or tok_sep == ""
    if _is_pool_word(tok) or _is_acronym_token(tok):
        act = (
            "focus" if cue in ("focus", "show", "switch to") else ("select" if cue in ("select", "target") else "send")
        )
        return (
            make_route_result("unmatched", act, "", raw_text, target_heard=tok, confidence=0.35),
            "explicit_cue",
        )
    if tok_l in _NON_TARGET_STOPWORDS or tok_l in _NON_TARGET_NOUNS:
        return None
    if explicit_entity and (tok[0].isupper() or has_punct_sep):
        act = "focus" if cue == "focus" else ("select" if cue in ("select", "target") else "send")
        return (
            make_route_result("unmatched", act, "", raw_text, target_heard=tok, confidence=0.35),
            "explicit_cue",
        )
    after_tok = after[tok_m.end() :]
    if cue == "tell" and (has_punct_sep or re.match(r"^to\b", after_tok, flags=re.IGNORECASE)):
        return (
            make_route_result("unmatched", "send", "", raw_text, target_heard=tok, confidence=0.35),
            "explicit_cue",
        )
    if cue in ("focus", "select", "target", "window", "agent") and tok[0].isupper():
        act = "focus" if cue == "focus" else ("select" if cue in ("select", "target") else "send")
        return (
            make_route_result("unmatched", act, "", raw_text, target_heard=tok, confidence=0.35),
            "explicit_cue",
        )
    return None


def _parse_transcript_route_with_reason(
    raw_text: str,
    roster: dict | None,
    wake_phrases: Sequence[str] = (),
) -> tuple[dict, str]:
    raw = (raw_text or "").strip()
    if not raw:
        return make_route_result("default", "send", "", "", confidence=1.0), "empty"
    stripped = strip_wake_prefix(raw, wake_phrases) if wake_phrases else raw
    if not stripped:
        return make_route_result("default", "send", "", raw, confidence=1.0), "wake_only"

    index = build_roster_index(roster)
    if not index:
        return make_route_result("default", "send", stripped, raw, confidence=1.0), "no_roster"

    cue_res = _parse_cue_route(stripped, raw, index)
    if cue_res is not None:
        return cue_res

    active = _match_active_leading(stripped, index)
    if active is not None:
        agent, rest = active
        act = "send" if rest else "select"
        return (
            make_route_result(
                "matched",
                act,
                rest,
                raw,
                target_address=agent["address"],
                target_code=agent["code"],
                target_heard=agent["code"],
                confidence=0.9 if rest else 0.95,
            ),
            "active_callsign",
        )

    spaced = _match_spaced_letters(stripped)
    if spaced:
        span, collapsed, _rem = spaced
        is_clear_acronym = len(collapsed) >= 3 or span.isupper() or "." in span
        if is_clear_acronym and 2 <= len(collapsed) <= 4 and collapsed not in _COMMON_UPPER_WORDS:
            return (
                make_route_result("unmatched", "send", "", raw, target_heard=span.strip(), confidence=0.35),
                "spaced_acronym",
            )

    first_m = re.match(r"^([^\s,.:;!?]+)(\s*[,.:;!?]+|\s+|$)", stripped)
    if first_m:
        first_tok = first_m.group(1).strip(_TRIM_PUNCT)
        has_sep = any(c in first_m.group(2) for c in ",.:;!?") or first_m.group(2) == ""
        if has_sep and _is_acronym_token(first_tok):
            return (
                make_route_result("unmatched", "send", "", raw, target_heard=first_tok, confidence=0.35),
                "acronym",
            )
        if _is_pool_word(first_tok):
            return (
                make_route_result("unmatched", "send", "", raw, target_heard=first_tok, confidence=0.35),
                "pool_word",
            )

    return make_route_result("default", "send", stripped, raw, confidence=1.0), "default"


def parse_transcript_route(
    raw_text: str,
    roster: dict | None,
    wake_phrases: Sequence[str] = (),
) -> dict:
    """Deterministically parse a plain transcript against the active callsign roster."""
    result, _reason = _parse_transcript_route_with_reason(raw_text, roster, wake_phrases)
    return result


def _clean_opt_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    return s or None


def _parse_confidence(value: object, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, str):
        try:
            return max(0.0, min(1.0, float(value.strip())))
        except ValueError:
            return default
    return default


def resolve_routed_speech(
    parsed_json: dict | None,
    roster: dict | None,
    wake_phrases: Sequence[str] = (),
    fallback_raw_text: str = "",
) -> dict:
    """Validate Gemini's JSON routing output deterministically against the active roster."""
    if not isinstance(parsed_json, dict):
        return parse_transcript_route(fallback_raw_text, roster, wake_phrases)

    raw_text = str(parsed_json.get("raw_text") or fallback_raw_text or "").strip()
    if not raw_text:
        return make_route_result("default", "send", "", "", confidence=1.0)

    has_explicit_command = "command" in parsed_json and isinstance(parsed_json.get("command"), str)
    command = str(parsed_json.get("command") or "").strip()
    if wake_phrases:
        command = strip_wake_prefix(command, wake_phrases)
    action_raw = str(parsed_json.get("action") or "send").strip().lower()
    action = action_raw if action_raw in _VALID_ACTIONS else "send"
    target_heard = _clean_opt_str(parsed_json.get("target_heard"))
    matched_code = _clean_opt_str(parsed_json.get("matched_code"))
    target_attempted = bool(parsed_json.get("target_attempted")) or bool(matched_code or target_heard)
    default_conf = 0.0 if target_attempted else 1.0
    confidence = _parse_confidence(parsed_json.get("confidence"), default_conf)

    if target_attempted:
        agent = lookup_roster_agent(roster, matched_code)
        if agent is None or confidence < CONFIDENCE_THRESHOLD:
            return make_route_result(
                "unmatched",
                action,
                "",
                raw_text,
                target_address=None,
                target_code=None,
                target_heard=target_heard or matched_code,
                confidence=confidence,
            )
        if not command and action == "send":
            action = "select"
        return make_route_result(
            "matched",
            action,
            command,
            raw_text,
            target_address=agent["address"],
            target_code=agent["code"],
            target_heard=target_heard or agent["code"],
            confidence=confidence,
        )

    # Safety net: only override Gemini target_attempted=false on exact active roster
    # matches or unmistakable spaced/dotted callsign attempts (never plain English/dev acronyms).
    if has_active_roster(roster):
        det, reason = _parse_transcript_route_with_reason(raw_text, roster, wake_phrases)
        if det["route_status"] == "matched" or reason == "spaced_acronym":
            return det

    cleaned_cmd = (
        command if has_explicit_command else (strip_wake_prefix(raw_text, wake_phrases) if wake_phrases else raw_text)
    )
    return make_route_result("default", "send", cleaned_cmd, raw_text, confidence=confidence)
