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
