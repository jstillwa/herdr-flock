#!/usr/bin/env python3
"""Shared Bifrost / Gemini API helpers for herdr-voice-agent (pure stdlib).

Discovers credentials and gateway base URL from environment variables, .env,
~/.local/share/herdr-voice-agent/config.json, or ~/.pi/agent/{auth,models*,mcp}.json.
Never hardcodes private gateway domains and never prints or logs secrets.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import voice_routing

DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts"
DEFAULT_STT_MODEL = "gemini-3.5-transcribe"
DEFAULT_SUMMARY_MODEL = "claude-haiku-4-5-20251001"
GOOGLE_DIRECT_BASE = "https://generativelanguage.googleapis.com"
_BIFROST_URL_VARS = ("HERDR_VOICE_BIFROST_URL", "BIFROST_BASE_URL")
_BIFROST_KEY_VARS = ("BIFROST_API_KEY",)
_BIFROST_PROVIDERS = ("bifrost", "bifrost-openai")
_MAX_ERROR_READ_BYTES = 4096
_MAX_ERROR_DETAIL_LEN = 160
_SECRET_HEADER_NAMES = frozenset({"authorization", "proxy-authorization", "x-goog-api-key", "x-api-key", "cookie"})
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)\b(authorization|proxy-authorization)\s*[:=]\s*(?:bearer|basic|token)\s+[^\s\"',;}\]]+"),
        r"\1: [REDACTED]",
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[^\s\"',;}\]]+"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(cookie|set-cookie)\s*[:=]\s*[^\r\n]+"), r"\1: [REDACTED]"),
    (
        re.compile(
            r"(?i)([\"']?(?:x-goog-api-key|x-api-key|api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|token)[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s\"',;}\]]+)"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bAIza[A-Za-z0-9_-]{12,}"), "[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{12,}"), "[REDACTED]"),
)
_CTRL_WS_RE = re.compile(r"[\x00-\x1f\x7f\s]+")


def data_dir() -> str:
    return os.environ.get(
        "HERDR_VOICE_HOME",
        os.path.expanduser("~/.local/share/herdr-voice-agent"),
    )


_data_dir = data_dir


def popen_hidden() -> dict:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def read_json(path: str) -> dict | list | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


_read_json = read_json


def write_json_atomic(path: str, payload: dict) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp, path)


def _read_dotenv_key(path: str, names: tuple[str, ...]) -> str | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                t = line.strip()
                if not t or t.startswith("#") or "=" not in t:
                    continue
                k, v = t.split("=", 1)
                if k.strip() not in names:
                    continue
                v = v.strip()
                if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                    v = v[1:-1]
                if v:
                    return v
    except OSError:
        return None
    return None


def _allow_dotenv() -> bool:
    return os.environ.get("HERDR_VOICE_ALLOW_DOTENV", "").strip().lower() in ("1", "true", "yes")


def _iter_dotenv_paths() -> list[str]:
    paths: list[str] = []
    cur = os.path.abspath(os.getcwd())
    while cur:
        candidate = os.path.join(cur, ".env")
        if os.path.isfile(candidate):
            paths.append(candidate)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return paths


def _search_dotenv(names: tuple[str, ...]) -> str | None:
    for path in _iter_dotenv_paths():
        val = _read_dotenv_key(path, names)
        if val:
            return val
    return None


def _search_dotenv_pair() -> tuple[str, str] | None:
    for path in _iter_dotenv_paths():
        url = _origin(_read_dotenv_key(path, _BIFROST_URL_VARS) or "")
        key = _read_dotenv_key(path, _BIFROST_KEY_VARS)
        if url and key:
            return url, key
    return None


def _origin(url: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def _env_bifrost_url() -> str | None:
    for var in _BIFROST_URL_VARS:
        orig = _origin(os.environ.get(var, ""))
        if orig:
            return orig
    return None


def _config_bifrost_pair() -> tuple[str | None, str | None]:
    cfg = _read_json(os.path.join(_data_dir(), "config.json"))
    if not isinstance(cfg, dict):
        return None, None
    url = _origin(cfg.get("bifrost_url", ""))
    raw_key = cfg.get("bifrost_api_key")
    key = str(raw_key).strip() if raw_key else None
    return url, key or None


def _first_provider_origin(entries: object, fields: tuple[str, ...]) -> str | None:
    if not isinstance(entries, dict):
        return None
    for name in _BIFROST_PROVIDERS:
        entry = entries.get(name)
        if not isinstance(entry, dict):
            continue
        for field in fields:
            orig = _origin(entry.get(field, ""))
            if orig:
                return orig
    return None


def _find_pi_bifrost_url() -> str | None:
    auth = _read_json(os.path.expanduser("~/.pi/agent/auth.json"))
    orig = _first_provider_origin(auth, ("baseUrl", "base_url", "url"))
    if orig:
        return orig

    for fname in ("models.json", "models-store.json"):
        ms = _read_json(os.path.expanduser(f"~/.pi/agent/{fname}"))
        providers = ms.get("providers") if isinstance(ms, dict) else None
        orig = _first_provider_origin(providers, ("baseUrl",))
        if orig:
            return orig

    mcp = _read_json(os.path.expanduser("~/.pi/agent/mcp.json"))
    servers = mcp.get("mcpServers") if isinstance(mcp, dict) else None
    b = servers.get("bifrost") if isinstance(servers, dict) else None
    return _origin(b.get("url", "")) if isinstance(b, dict) else None


def _find_pi_bifrost_key() -> str | None:
    auth = _read_json(os.path.expanduser("~/.pi/agent/auth.json"))
    if not isinstance(auth, dict):
        return None
    for name in _BIFROST_PROVIDERS:
        entry = auth.get(name)
        if not isinstance(entry, dict):
            continue
        key = entry.get("key") or entry.get("apiKey") or entry.get("token")
        if key:
            return str(key)
    return None


def find_bifrost_base_url() -> str | None:
    env_url = _env_bifrost_url()
    if env_url:
        return env_url
    if _allow_dotenv():
        dot_url = _origin(_search_dotenv(_BIFROST_URL_VARS) or "")
        if dot_url:
            return dot_url
    cfg_url, _cfg_key = _config_bifrost_pair()
    if cfg_url:
        return cfg_url
    return _find_pi_bifrost_url()


def find_bifrost_key() -> str | None:
    env_key = os.environ.get("BIFROST_API_KEY")
    if env_key:
        return env_key
    if _allow_dotenv():
        dot_key = _search_dotenv(_BIFROST_KEY_VARS)
        if dot_key:
            return dot_key
    _cfg_url, cfg_key = _config_bifrost_pair()
    if cfg_key:
        return cfg_key
    return _find_pi_bifrost_key()


def resolve_bifrost_credentials() -> tuple[str, str] | None:
    """Resolve an origin-bound (base_url, api_key) pair from a consistent trust tier.

    Workspace .env URLs can never redirect a global key from env, config.json,
    or ~/.pi/agent/auth.json unless HERDR_VOICE_ALLOW_DOTENV=1 is explicitly set.
    """
    env_url = _env_bifrost_url()
    env_key = os.environ.get("BIFROST_API_KEY") or None
    cfg_url, cfg_key = _config_bifrost_pair()
    pi_url = _find_pi_bifrost_url()
    pi_key = _find_pi_bifrost_key()

    if _allow_dotenv():
        dot_url = _origin(_search_dotenv(_BIFROST_URL_VARS) or "")
        dot_key = _search_dotenv(_BIFROST_KEY_VARS)
        url = env_url or dot_url or cfg_url or pi_url
        key = env_key or dot_key or cfg_key or pi_key
        return (url, key) if (url and key) else None

    if env_url and env_key:
        return env_url, env_key
    if env_url and (cfg_key or pi_key):
        return env_url, (cfg_key or pi_key or "")
    if cfg_url and cfg_key:
        return cfg_url, cfg_key
    if cfg_url and (env_key or pi_key):
        return cfg_url, (env_key or pi_key or "")
    if pi_url and pi_key:
        return pi_url, pi_key
    if pi_url and (env_key or cfg_key):
        return pi_url, (env_key or cfg_key or "")

    return _search_dotenv_pair()


def find_google_direct_key() -> str | None:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(var):
            return os.environ[var]
    if _allow_dotenv():
        return _search_dotenv(("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    return None


def resolve_gemini_route() -> tuple[str, dict[str, str]]:
    """Return (base_url, auth_headers) for Gemini /genai/v1beta or direct v1beta."""
    creds = resolve_bifrost_credentials()
    if creds:
        b_url, b_key = creds
        return f"{b_url}/genai/v1beta", {"Authorization": f"Bearer {b_key}"}

    g_key = find_google_direct_key()
    if g_key:
        return f"{GOOGLE_DIRECT_BASE}/v1beta", {"x-goog-api-key": g_key}

    if find_bifrost_key() and not find_bifrost_base_url():
        raise RuntimeError(
            "Bifrost API key found, but gateway URL is not configured "
            "(set HERDR_VOICE_BIFROST_URL or ~/.local/share/herdr-voice-agent/config.json)"
        )
    raise RuntimeError(
        "No Bifrost or Gemini API key found "
        "(set BIFROST_API_KEY + HERDR_VOICE_BIFROST_URL, configure ~/.pi/agent/auth.json, or set GEMINI_API_KEY)"
    )


def has_tts_api_credentials() -> bool:
    try:
        resolve_gemini_route()
        return True
    except RuntimeError:
        return False


def _header_secrets(headers: dict[str, str]) -> tuple[str, ...]:
    found: set[str] = set()
    for name, raw_val in headers.items():
        name_l = name.lower()
        if name_l not in _SECRET_HEADER_NAMES:
            continue
        val = str(raw_val).strip()
        if not val:
            continue
        if name_l in ("authorization", "proxy-authorization"):
            parts = val.split(None, 1)
            candidate = parts[1].strip() if len(parts) == 2 else val
            if len(candidate) >= 6:
                found.add(candidate)
        elif name_l == "cookie":
            if len(val) >= 6:
                found.add(val)
            for chunk in val.split(";"):
                if "=" not in chunk:
                    continue
                cval = chunk.split("=", 1)[1].strip()
                if len(cval) >= 6:
                    found.add(cval)
        elif len(val) >= 6:
            found.add(val)
    return tuple(sorted(found, key=len, reverse=True))


def _extract_error_message(raw: str) -> str:
    stripped = raw.strip()
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                parts = [
                    str(err[k]).strip() for k in ("status", "message") if isinstance(err.get(k), str) and err[k].strip()
                ]
                return ": ".join(parts)
            if isinstance(err, str) and err.strip():
                return err.strip()
            for field in ("message", "detail"):
                if isinstance(obj.get(field), str) and obj[field].strip():
                    return obj[field].strip()
            return ""
    return raw


def _redact_error_detail(raw: str, secrets: tuple[str, ...] = ()) -> str:
    text = _extract_error_message(raw)
    if not text:
        return ""
    for secret in secrets:
        if secret in text:
            text = text.replace(secret, "[REDACTED]")
    for pattern, repl in _REDACT_PATTERNS:
        text = pattern.sub(repl, text)
    text = _CTRL_WS_RE.sub(" ", text).strip()
    if len(text) > _MAX_ERROR_DETAIL_LEN:
        text = text[: _MAX_ERROR_DETAIL_LEN - 3].rstrip() + "..."
    return text


def _post_json(url: str, body: dict, headers: dict[str, str], timeout: int = 25) -> dict:
    h = dict(headers)
    h["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=h,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            raw_body = e.read(_MAX_ERROR_READ_BYTES).decode("utf-8", "replace")
        except OSError:
            raw_body = ""
        detail = _redact_error_detail(raw_body, _header_secrets(headers))
        msg = f"API HTTP {e.code}: {detail}" if detail else f"API HTTP {e.code}"
        raise RuntimeError(msg) from e


def pcm_to_wav(
    pcm_bytes: bytes,
    sample_rate: int = 24000,
    channels: int = 1,
    sampwidth: int = 2,
) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sampwidth)
        w.setframerate(sample_rate)
        w.writeframes(pcm_bytes)
    return buf.getvalue()


_pcm_to_wav = pcm_to_wav


def _looks_like_mp3(data: bytes) -> bool:
    if len(data) < 4:
        return False
    if data[:3] == b"ID3":
        return True
    return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0


def _parse_rate(mime: str, default: int = 24000) -> int:
    if not mime:
        return default
    for part in mime.split(";"):
        part = part.strip().lower()
        if part.startswith("rate="):
            try:
                return int(part.split("=", 1)[1])
            except ValueError:
                pass
    return default


def normalize_audio_bytes(raw: bytes, mime: str = "") -> tuple[bytes, str]:
    """Normalize API audio payload into playable WAV or MP3 bytes."""
    mime_l = (mime or "").lower()
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return raw, "wav"
    if "mp3" in mime_l and _looks_like_mp3(raw):
        return raw, "mp3"
    return _pcm_to_wav(raw, sample_rate=_parse_rate(mime_l, 24000)), "wav"


def gemini_tts(
    text: str,
    voice: str = "Kore",
    model: str | None = None,
    timeout: int = 25,
) -> tuple[bytes, str]:
    """Synthesize speech using a Google Gemini TTS model on Bifrost (or Google direct)."""
    base, headers = resolve_gemini_route()
    model = (model or os.environ.get("HERDR_VOICE_TTS_MODEL") or DEFAULT_TTS_MODEL).strip()
    if model.startswith("gemini/"):
        model = model.split("/", 1)[1]
    url = f"{base}/models/{model}:generateContent"
    body = {
        "systemInstruction": {
            "parts": [
                {
                    "text": (
                        "You are a text-to-speech engine. Read the user's text aloud verbatim, "
                        "naturally and clearly, without adding, omitting, or answering anything."
                    )
                }
            ]
        },
        "contents": [{"parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice or "Kore"}}},
        },
    }
    resp = _post_json(url, body, headers=headers, timeout=timeout)
    candidates = resp.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    inline = None
    for p in parts:
        if isinstance(p, dict) and p.get("inlineData"):
            inline = p["inlineData"]
            break
    if not inline or not inline.get("data"):
        raise RuntimeError("Gemini TTS returned no audio data")

    raw = base64.b64decode(inline["data"])
    return normalize_audio_bytes(raw, inline.get("mimeType") or "")


def gemini_transcribe(
    wav_bytes: bytes,
    language: str | None = None,
    model: str | None = None,
    timeout: int = 45,
) -> str:
    """Transcribe a WAV recording using Gemini Transcribe on Bifrost (or Google direct)."""
    base, headers = resolve_gemini_route()
    model = (model or os.environ.get("HERDR_VOICE_STT_MODEL") or DEFAULT_STT_MODEL).strip()
    if model.startswith("gemini/"):
        model = model.split("/", 1)[1]
    url = f"{base}/models/{model}:generateContent"
    prompt = (
        "Transcribe the spoken words accurately and verbatim. Output only the transcript text, "
        "with no commentary or quotation marks. If there is no speech or only noise, output an empty string."
    )
    if language:
        prompt += f" Primary language hint: {language}."
    body = {
        "contents": [
            {
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": "audio/wav",
                            "data": base64.b64encode(wav_bytes).decode("ascii"),
                        }
                    },
                    {"text": prompt},
                ]
            }
        ]
    }
    resp = _post_json(url, body, headers=headers, timeout=timeout)
    candidates = resp.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()


def _build_routed_stt_prompt(
    roster: dict | None,
    wake_phrases: tuple[str, ...] | list[str] = (),
    language: str | None = None,
) -> str:
    roster_table = voice_routing.format_roster_prompt_table(roster)
    wake_hint = ", ".join(p.strip() for p in wake_phrases if str(p).strip()) or "none"
    lang_hint = f" Primary language hint: {language}." if language else ""
    return (
        "Transcribe the spoken audio and extract any optional window/agent callsign target.\n"
        "Output STRICT JSON ONLY with no markdown fences and no extra text:\n"
        '{"raw_text": string, "command": string, "action": "send"|"select"|"focus", '
        '"target_attempted": boolean, "target_heard": string|null, '
        '"matched_code": string|null, "confidence": number}\n\n'
        f"Leading wake phrases to strip from command: {wake_hint}.\n"
        f"Active callsign roster (code and space):\n{roster_table}\n\n"
        "Rules:\n"
        "- raw_text: verbatim transcript of what was spoken (empty string if silence/noise).\n"
        "- If the speaker addresses a window/agent by callsign at the start (e.g. 'TLC, unzip the file', "
        "'T L C run tests', 'Alpha run tests', 'focus Bravo', 'select TLC', 'tell Echo to stop'), set "
        "target_attempted=true, target_heard to the spoken callsign text, matched_code to the exact code "
        "from the active roster if confident else null, and confidence from 0.0 to 1.0.\n"
        "- action is 'focus' for explicit focus/show/switch-window intent, 'select' if only the callsign "
        "or 'select X' was spoken with no command, otherwise 'send'.\n"
        "- Put the remaining prompt in command, stripping any leading wake phrase, callsign, and filler "
        "punctuation or 'to'.\n"
        "- If the speaker clearly tried to address a window/callsign NOT in the active roster "
        "(e.g. 'BLC unzip the file', 'tell XYZ', 'focus Charlie' when not listed), set "
        "target_attempted=true, matched_code=null, target_heard='<what they said>', command='', "
        "and confidence between 0.0 and 0.5.\n"
        "- If the speaker gave a normal prompt with NO target/callsign (e.g. 'run the tests', "
        "'what is the status'), set target_attempted=false, matched_code=null, target_heard=null, "
        "action='send', confidence=1.0, and put the prompt (without wake phrase) in command.\n"
        "- Never invent a callsign not listed in the active roster."
        f"{lang_hint}"
    )


def gemini_transcribe_routed(
    wav_bytes: bytes,
    roster: dict | None,
    wake_phrases: tuple[str, ...] | list[str] = (),
    language: str | None = None,
    model: str | None = None,
    timeout: int = 45,
) -> dict:
    """Single-call Gemini STT + callsign extraction with strict deterministic roster validation."""
    if not voice_routing.has_active_roster(roster):
        raw_text = gemini_transcribe(wav_bytes, language=language, model=model, timeout=timeout)
        return voice_routing.default_route_result(raw_text, wake_phrases)

    base, headers = resolve_gemini_route()
    model = (model or os.environ.get("HERDR_VOICE_STT_MODEL") or DEFAULT_STT_MODEL).strip()
    if model.startswith("gemini/"):
        model = model.split("/", 1)[1]
    url = f"{base}/models/{model}:generateContent"
    prompt = _build_routed_stt_prompt(roster, wake_phrases=wake_phrases, language=language)
    body = {
        "contents": [
            {
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": "audio/wav",
                            "data": base64.b64encode(wav_bytes).decode("ascii"),
                        }
                    },
                    {"text": prompt},
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    resp = _post_json(url, body, headers=headers, timeout=timeout)
    candidates = resp.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    raw_output = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    parsed = voice_routing.extract_json_object(raw_output)
    return voice_routing.resolve_routed_speech(
        parsed,
        roster,
        wake_phrases=wake_phrases,
        fallback_raw_text=raw_output if parsed is None else "",
    )


def llm_complete(
    user_text: str,
    system_prompt: str,
    model: str | None = None,
    max_tokens: int = 512,
    timeout: int = 20,
) -> str:
    """Run a single text completion via Bifrost (Anthropic or Gemini) or Google direct."""
    model = (model or os.environ.get("HERDR_VOICE_SUMMARY_MODEL") or DEFAULT_SUMMARY_MODEL).strip()
    if model == "haiku":
        model = DEFAULT_SUMMARY_MODEL

    creds = resolve_bifrost_credentials()

    if model.startswith("gemini") or not creds:
        base, headers = resolve_gemini_route()
        m = model.split("/", 1)[1] if "/" in model else model
        if not m.startswith("gemini"):
            m = "gemini-3.8-flash"
        url = f"{base}/models/{m}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"parts": [{"text": user_text}]}],
        }
        resp = _post_json(url, body, headers=headers, timeout=timeout)
        candidates = resp.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()

    b_url, b_key = creds
    m = model.split("/", 1)[1] if model.startswith("anthropic/") else model
    url = f"{b_url}/anthropic/v1/messages"
    body = {
        "model": m,
        "max_tokens": max_tokens,
        "system": system_prompt,
        "messages": [{"role": "user", "content": user_text}],
    }
    headers = {
        "Authorization": f"Bearer {b_key}",
        "anthropic-version": "2023-06-01",
    }
    resp = _post_json(url, body, headers=headers, timeout=timeout)
    content = resp.get("content") or []
    return "".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text").strip()


def bifrost_summarize(
    raw_text: str,
    system_prompt: str,
    model: str | None = None,
    timeout: int = 20,
) -> str:
    wrapped = f"<agent_reply>\n{raw_text}\n</agent_reply>\n\nSummarize the agent reply above for speech."
    return llm_complete(wrapped, system_prompt, model=model, max_tokens=256, timeout=timeout)
