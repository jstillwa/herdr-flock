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
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import wave

DEFAULT_TTS_MODEL = "gemini-3.8-flash-lite-tts"
DEFAULT_STT_MODEL = "gemini-3.5-transcribe"
DEFAULT_SUMMARY_MODEL = "claude-haiku-4-5-20251001"
GOOGLE_DIRECT_BASE = "https://generativelanguage.googleapis.com"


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


def _search_dotenv(names: tuple[str, ...]) -> str | None:
    cur = os.path.abspath(os.getcwd())
    while cur:
        val = _read_dotenv_key(os.path.join(cur, ".env"), names)
        if val:
            return val
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return None


def _origin(url: str) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None


def find_bifrost_base_url() -> str | None:
    for var in ("HERDR_VOICE_BIFROST_URL", "BIFROST_BASE_URL"):
        val = os.environ.get(var)
        if val and _origin(val):
            return _origin(val)

    env_val = _search_dotenv(("HERDR_VOICE_BIFROST_URL", "BIFROST_BASE_URL"))
    if env_val and _origin(env_val):
        return _origin(env_val)

    cfg = _read_json(os.path.join(_data_dir(), "config.json"))
    if isinstance(cfg, dict):
        orig = _origin(cfg.get("bifrost_url", ""))
        if orig:
            return orig

    auth = _read_json(os.path.expanduser("~/.pi/agent/auth.json"))
    if isinstance(auth, dict):
        for name in ("bifrost", "bifrost-openai"):
            entry = auth.get(name)
            if isinstance(entry, dict):
                for field in ("baseUrl", "base_url", "url"):
                    orig = _origin(entry.get(field, ""))
                    if orig:
                        return orig

    for fname in ("models.json", "models-store.json"):
        ms = _read_json(os.path.expanduser(f"~/.pi/agent/{fname}"))
        if isinstance(ms, dict):
            providers = ms.get("providers") or {}
            if isinstance(providers, dict):
                for name in ("bifrost", "bifrost-openai"):
                    prov = providers.get(name)
                    if isinstance(prov, dict):
                        orig = _origin(prov.get("baseUrl", ""))
                        if orig:
                            return orig

    mcp = _read_json(os.path.expanduser("~/.pi/agent/mcp.json"))
    if isinstance(mcp, dict):
        servers = mcp.get("mcpServers") or {}
        if isinstance(servers, dict):
            b = servers.get("bifrost")
            if isinstance(b, dict):
                orig = _origin(b.get("url", ""))
                if orig:
                    return orig

    return None


def find_bifrost_key() -> str | None:
    if os.environ.get("BIFROST_API_KEY"):
        return os.environ["BIFROST_API_KEY"]

    val = _search_dotenv(("BIFROST_API_KEY",))
    if val:
        return val

    cfg = _read_json(os.path.join(_data_dir(), "config.json"))
    if isinstance(cfg, dict) and cfg.get("bifrost_api_key"):
        return str(cfg["bifrost_api_key"])

    auth = _read_json(os.path.expanduser("~/.pi/agent/auth.json"))
    if isinstance(auth, dict):
        for name in ("bifrost", "bifrost-openai"):
            entry = auth.get(name)
            if isinstance(entry, dict):
                key = entry.get("key") or entry.get("apiKey") or entry.get("token")
                if key:
                    return str(key)
    return None


def find_google_direct_key() -> str | None:
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(var):
            return os.environ[var]
    return _search_dotenv(("GEMINI_API_KEY", "GOOGLE_API_KEY"))


def resolve_gemini_route() -> tuple[str, dict[str, str]]:
    """Return (base_url, auth_headers) for Gemini /genai/v1beta or direct v1beta."""
    b_key = find_bifrost_key()
    b_url = find_bifrost_base_url()
    if b_key and b_url:
        return f"{b_url}/genai/v1beta", {"Authorization": f"Bearer {b_key}"}

    g_key = find_google_direct_key()
    if g_key:
        return f"{GOOGLE_DIRECT_BASE}/v1beta", {"x-goog-api-key": g_key}

    if b_key and not b_url:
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
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"API HTTP {e.code}: {detail}") from e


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

    b_key = find_bifrost_key()
    b_url = find_bifrost_base_url()

    if model.startswith("gemini") or not (b_key and b_url):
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
