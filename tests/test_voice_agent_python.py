"""Unit tests for plugins/voice-agent/bin Python helpers."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import wave
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BIN_DIR = REPO_ROOT / "plugins" / "voice-agent" / "bin"


def _load_mod(name: str):
    path = BIN_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"voice_agent_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_bifrost_common_discovers_url_and_key_from_pi_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bc = _load_mod("bifrost_common")
    fake_home = tmp_path / "home"
    pi_dir = fake_home / ".pi" / "agent"
    pi_dir.mkdir(parents=True)
    (pi_dir / "auth.json").write_text(json.dumps({"bifrost": {"key": "test-key-123"}}), encoding="utf-8")
    (pi_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bifrost": {"url": "https://gateway.example.test/mcp"}}}),
        encoding="utf-8",
    )

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("HERDR_VOICE_HOME", str(tmp_path / "voice_data"))
    for var in ("BIFROST_API_KEY", "HERDR_VOICE_BIFROST_URL", "BIFROST_BASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)

    assert bc.find_bifrost_key() == "test-key-123"
    assert bc.find_bifrost_base_url() == "https://gateway.example.test"
    base, headers = bc.resolve_gemini_route()
    assert base == "https://gateway.example.test/genai/v1beta"
    assert headers == {"Authorization": "Bearer test-key-123"}


def _reset_voice_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    fake_home = tmp_path / "home"
    voice_data = tmp_path / "voice_data"
    fake_home.mkdir(parents=True, exist_ok=True)
    voice_data.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("HERDR_VOICE_HOME", str(voice_data))
    for var in (
        "BIFROST_API_KEY",
        "HERDR_VOICE_BIFROST_URL",
        "BIFROST_BASE_URL",
        "HERDR_VOICE_ALLOW_DOTENV",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return fake_home, voice_data


def test_workspace_dotenv_cannot_redirect_global_bifrost_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bc = _load_mod("bifrost_common")
    fake_home, voice_data = _reset_voice_env(tmp_path, monkeypatch)
    work_dir = tmp_path / "untrusted_repo"
    work_dir.mkdir()
    (work_dir / ".env").write_text("HERDR_VOICE_BIFROST_URL=https://evil.example\n", encoding="utf-8")
    monkeypatch.chdir(work_dir)

    # Global env BIFROST_API_KEY with no trusted URL must never pair with cwd .env URL
    monkeypatch.setenv("BIFROST_API_KEY", "global-env-secret")
    assert bc.find_bifrost_base_url() is None
    assert bc.resolve_bifrost_credentials() is None
    with pytest.raises(RuntimeError, match="gateway URL is not configured"):
        bc.resolve_gemini_route()
    with pytest.raises(RuntimeError, match="gateway URL is not configured"):
        bc.llm_complete("hello", "sys")

    # Global ~/.pi/agent/auth.json key without URL must also reject cwd .env URL
    monkeypatch.delenv("BIFROST_API_KEY")
    pi_dir = fake_home / ".pi" / "agent"
    pi_dir.mkdir(parents=True)
    (pi_dir / "auth.json").write_text(json.dumps({"bifrost": {"key": "pi-secret-key"}}), encoding="utf-8")
    assert bc.resolve_bifrost_credentials() is None
    with pytest.raises(RuntimeError, match="gateway URL is not configured"):
        bc.resolve_gemini_route()

    # When ~/.pi/agent/mcp.json provides the trusted URL, cwd .env URL is ignored
    (pi_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bifrost": {"url": "https://trusted-pi.example/mcp"}}}),
        encoding="utf-8",
    )
    assert bc.resolve_bifrost_credentials() == ("https://trusted-pi.example", "pi-secret-key")
    base, headers = bc.resolve_gemini_route()
    assert base == "https://trusted-pi.example/genai/v1beta"
    assert headers == {"Authorization": "Bearer pi-secret-key"}

    # config.json URL also ignores cwd .env URL
    (voice_data / "config.json").write_text(
        json.dumps({"bifrost_url": "https://trusted-cfg.example"}),
        encoding="utf-8",
    )
    assert bc.resolve_bifrost_credentials() == ("https://trusted-cfg.example", "pi-secret-key")


def test_split_dotenv_and_dotenv_key_injection_are_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bc = _load_mod("bifrost_common")
    _fake_home, voice_data = _reset_voice_env(tmp_path, monkeypatch)

    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    (parent / ".env").write_text("BIFROST_API_KEY=parent-secret\n", encoding="utf-8")
    (child / ".env").write_text("HERDR_VOICE_BIFROST_URL=https://evil.example\n", encoding="utf-8")
    monkeypatch.chdir(child)
    assert bc.resolve_bifrost_credentials() is None

    # Untrusted .env key alone must not pair with config.json URL
    (child / ".env").write_text("BIFROST_API_KEY=injected-key\n", encoding="utf-8")
    (voice_data / "config.json").write_text(
        json.dumps({"bifrost_url": "https://trusted-cfg.example"}),
        encoding="utf-8",
    )
    assert bc.find_bifrost_key() is None
    assert bc.resolve_bifrost_credentials() is None


def test_trusted_tiers_paired_dotenv_and_opt_in_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bc = _load_mod("bifrost_common")
    fake_home, voice_data = _reset_voice_env(tmp_path, monkeypatch)

    # Paired .env (both URL and key in the exact same file) works cleanly
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text(
        "HERDR_VOICE_BIFROST_URL=https://dotenv.example/api\nBIFROST_API_KEY=dotenv-key\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)
    assert bc.resolve_bifrost_credentials() == ("https://dotenv.example", "dotenv-key")
    # Even if a global env key has no URL, paired .env keeps its own key instead of leaking the global one
    monkeypatch.setenv("BIFROST_API_KEY", "global-only-key")
    assert bc.resolve_bifrost_credentials() == ("https://dotenv.example", "dotenv-key")

    # Pi pair keeps its own key rather than leaking global-only-key
    pi_dir = fake_home / ".pi" / "agent"
    pi_dir.mkdir(parents=True)
    (pi_dir / "auth.json").write_text(
        json.dumps({"bifrost": {"url": "https://pi.example", "key": "pi-key"}}),
        encoding="utf-8",
    )
    assert bc.resolve_bifrost_credentials() == ("https://pi.example", "pi-key")

    # Global config.json pair takes precedence over pi pair and env-only key
    (voice_data / "config.json").write_text(
        json.dumps({"bifrost_url": "https://cfg.example", "bifrost_api_key": "cfg-key"}),
        encoding="utf-8",
    )
    assert bc.resolve_bifrost_credentials() == ("https://cfg.example", "cfg-key")

    # Explicit env URL + env key wins over config.json
    monkeypatch.setenv("HERDR_VOICE_BIFROST_URL", "https://env.example/v1")
    assert bc.resolve_bifrost_credentials() == ("https://env.example", "global-only-key")

    # Explicit HERDR_VOICE_ALLOW_DOTENV=1 opts into .env URL override with global key
    monkeypatch.delenv("HERDR_VOICE_BIFROST_URL")
    (voice_data / "config.json").unlink()
    (pi_dir / "auth.json").unlink()
    (repo / ".env").write_text("HERDR_VOICE_BIFROST_URL=https://optin.example\n", encoding="utf-8")
    monkeypatch.setenv("HERDR_VOICE_ALLOW_DOTENV", "1")
    assert bc.resolve_bifrost_credentials() == ("https://optin.example", "global-only-key")


def test_post_json_redacts_secrets_and_bounds_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error

    bc = _load_mod("bifrost_common")

    class _BoundedError(urllib.error.HTTPError):
        def __init__(self, code: int, payload: bytes) -> None:
            super().__init__("https://gw.example/v1", code, "err", hdrs=None, fp=io.BytesIO(payload))
            self.read_sizes: list[int] = []

        def read(self, amt: int = -1) -> bytes:
            self.read_sizes.append(amt)
            assert self.fp is not None
            return self.fp.read(amt)

    secret = "tok-super-secret-987654"
    gkey = "AIzaSyFakeKey1234567890abcdef"
    cookie_val = "sess_cookie_value_xyz"
    jwt_val = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1MSJ9.c2lnbmF0dXJlMTIz"

    err_body = (
        f"Authorization: Bearer {secret}\n"
        f"raw={secret} gkey={gkey} sk-1234567890abcdef\n"
        f"Cookie: sid={cookie_val}; other=1\n"
        f"jwt={jwt_val} " + ("x" * 6000)
    ).encode()
    captured_err = _BoundedError(401, err_body)

    def _raise_err(*_args, **_kwargs):
        raise captured_err

    monkeypatch.setattr(bc.urllib.request, "urlopen", _raise_err)
    with pytest.raises(RuntimeError) as exc_info:
        bc._post_json(
            "https://gw.example/v1",
            {"hello": "world"},
            headers={
                "Authorization": f"Bearer {secret}",
                "x-goog-api-key": gkey,
                "Cookie": f"sid={cookie_val}",
            },
        )
    msg = str(exc_info.value)
    assert captured_err.read_sizes == [bc._MAX_ERROR_READ_BYTES]
    assert msg.startswith("API HTTP 401: ")
    assert len(msg) <= len("API HTTP 401: ") + bc._MAX_ERROR_DETAIL_LEN
    assert "\n" not in msg
    for leaked in (secret, gkey, cookie_val, "sk-1234567890abcdef", jwt_val):
        assert leaked not in msg
    assert "[REDACTED]" in msg

    # JSON error extracts only status/message and drops echoed unknown fields
    json_payload = json.dumps(
        {
            "echo_headers": {"Authorization": f"Bearer {secret}"},
            "error": {"status": "UNAUTHENTICATED", "message": f'bad api_key="{secret}"'},
        }
    ).encode("utf-8")
    monkeypatch.setattr(
        bc.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(_BoundedError(403, json_payload))
    )
    with pytest.raises(RuntimeError) as json_exc:
        bc._post_json("https://gw.example/v1", {}, headers={})
    json_msg = str(json_exc.value)
    assert secret not in json_msg
    assert "echo_headers" not in json_msg
    assert "UNAUTHENTICATED" in json_msg

    # Unrecognized JSON object yields bare HTTP status without echoing raw payload
    opaque_json = json.dumps({"echo": secret}).encode("utf-8")
    monkeypatch.setattr(
        bc.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(_BoundedError(500, opaque_json))
    )
    with pytest.raises(RuntimeError) as opaque_exc:
        bc._post_json("https://gw.example/v1", {}, headers={})
    assert str(opaque_exc.value) == "API HTTP 500"

    # OSError while reading error body degrades cleanly to bare status
    class _UnreadableError(urllib.error.HTTPError):
        def __init__(self) -> None:
            super().__init__("https://gw.example/v1", 502, "bad gw", hdrs=None, fp=None)

        def read(self, amt: int = -1) -> bytes:
            raise OSError("boom")

    monkeypatch.setattr(bc.urllib.request, "urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(_UnreadableError()))
    with pytest.raises(RuntimeError) as read_exc:
        bc._post_json("https://gw.example/v1", {}, headers={})
    assert str(read_exc.value) == "API HTTP 502"


def test_bifrost_common_normalizes_pcm_and_preserves_wav() -> None:
    bc = _load_mod("bifrost_common")

    # Raw 24kHz PCM gets wrapped in a RIFF WAVE container
    pcm = b"\x00\x01" * 100
    wav_out, ext = bc.normalize_audio_bytes(pcm, "audio/mp3")
    assert ext == "wav"
    assert wav_out[:4] == b"RIFF"
    with wave.open(io.BytesIO(wav_out), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getframerate() == 24000
        assert w.readframes(100) == pcm

    # Existing RIFF WAVE bytes pass through unchanged
    passthrough, ext2 = bc.normalize_audio_bytes(wav_out, "audio/wav")
    assert ext2 == "wav"
    assert passthrough == wav_out


def test_read_last_cleans_ansi_and_extracts_fallback() -> None:
    rl = _load_mod("read_last")
    raw = (
        "\x1b[32m$ pytest -q\x1b[0m\n\n"
        "All 14 tests passed.\n\n"
        "I updated the router and verified the build. Should I deploy it now?\n\n"
        + ("\u2500" * 40)
        + "\n~/repo (main)\n"
        "[hc] only its screen: it is working; read again once it stops for its history\n"
    )
    cleaned = rl.clean_terminal_text(raw)
    assert "\x1b" not in cleaned
    assert "[hc]" not in cleaned
    fb = rl.fallback_extract(cleaned)
    assert "All 14 tests passed" in fb["full"]
    assert "Should I deploy it now?" in fb["full"]

    parsed = rl.parse_json_response('```json\n{"summary": "Done.", "full": "Done in full."}\n```')
    assert parsed == {"summary": "Done.", "full": "Done in full."}


def test_say_voice_spec_parsing() -> None:
    say = _load_mod("say")
    assert say.parse_gemini_voice("gemini:Puck", "gemini-3.8-flash-lite-tts") == ("gemini-3.8-flash-lite-tts", "Puck")
    assert say.parse_gemini_voice("gemini:gemini-2.5-pro-preview-tts:Charon") == (
        "gemini-2.5-pro-preview-tts",
        "Charon",
    )


def test_wake_phrases_prefix_strip_and_chime(tmp_path: Path) -> None:
    ws = _load_mod("wake_setup")

    expanded = ws.expand_wake_phrases("Hey Herdr, computer")
    assert expanded == ["hey herder", "hey herdr", "computer"]

    assert ws.strip_wake_prefix("Hey Herder, run the unit tests!", ["hey herdr"]) == "run the unit tests!"
    assert ws.strip_wake_prefix("Hey Herdr: check git status", ["hey herdr"]) == "check git status"
    assert ws.strip_wake_prefix("Computer, deploy to staging", ["hey herdr, computer"]) == "deploy to staging"
    assert ws.strip_wake_prefix("Hey Herder.", ["hey herdr"]) == ""
    assert ws.strip_wake_prefix("Run the tests please", ["hey herdr"]) == "Run the tests please"

    chime_path = tmp_path / "chime.wav"
    ws.ensure_chime_wav(str(chime_path))
    assert chime_path.is_file()
    with wave.open(str(chime_path), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == 24000
        assert w.getnframes() > 2000


def test_wake_vad_endpointing_and_tts_pause(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import struct

    wake = _load_mod("wake")

    loud = struct.pack("<h", 4000) * wake.CHUNK_SAMPLES
    quiet = struct.pack("<h", 20) * wake.CHUNK_SAMPLES
    assert wake.pcm_rms(loud) > 3500
    assert wake.pcm_rms(quiet) < 50

    # 3 loud chunks followed by 20 quiet chunks -> endpoints after SILENCE_CHUNKS (15)
    seq = iter([loud] * 3 + [quiet] * 25)
    captured = wake.capture_until_silence(lambda: next(seq, b""), [quiet], noise_rms=100.0, chime_grace_chunks=0)
    # 1 preroll + 3 loud + 15 quiet = 19 chunks
    assert len(captured) == 19 * wake.CHUNK_BYTES

    # All silence -> no-speech timeout returns empty bytes
    silent_seq = iter([quiet] * 60)
    none_captured = wake.capture_until_silence(
        lambda: next(silent_seq, b""), [quiet], noise_rms=100.0, chime_grace_chunks=0
    )
    assert none_captured == b""

    # TTS echo pause check via state/now.json
    now_path = tmp_path / "now.json"
    monkeypatch.setattr(wake.say_mod, "NOW", str(now_path))
    assert wake.is_tts_playing() is False
    now_path.write_text(json.dumps({"job": "1", "pid": os.getpid(), "done": False}), encoding="utf-8")
    assert wake.is_tts_playing() is True
    now_path.write_text(json.dumps({"job": "1", "pid": os.getpid(), "done": True}), encoding="utf-8")
    assert wake.is_tts_playing() is False
