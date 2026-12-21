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


def test_say_piper_and_gemini_exceptions_fall_back_and_clear_now_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F-023: synthesis exceptions on sentence 0 or 1 never deadlock consumer or wake.py."""
    import threading
    import time
    import types

    say = _load_mod("say")
    wake = _load_mod("wake")

    state_dir = tmp_path / "state"
    voices_dir = tmp_path / "voices"
    state_dir.mkdir()
    voices_dir.mkdir()
    (voices_dir / "testpack.onnx").write_bytes(b"fake")
    (voices_dir / "testpack.onnx.json").write_text("{}", encoding="utf-8")
    now_path = state_dir / "now.json"
    monkeypatch.setattr(say, "STATE", str(state_dir))
    monkeypatch.setattr(say, "VOICES", str(voices_dir))
    monkeypatch.setattr(say, "NOW", str(now_path))
    monkeypatch.setattr(wake.say_mod, "NOW", str(now_path))

    for fail_idx in (0, 1):
        say.stopping.clear()
        calls: list[str] = []
        fallback_jobs: list[dict] = []

        class _FakeProc:
            def wait(self) -> int:
                return 0

            def poll(self) -> int:
                return 0

        def _make_piper_cls(recorded: list[str], target_idx: int):
            class _FakePiperVoice:
                @classmethod
                def load(cls, _path: str):
                    return cls()

                def synthesize_wav(self, text: str, w: wave.Wave_write, syn_config=None) -> None:
                    recorded.append(text)
                    if len(recorded) - 1 == target_idx:
                        raise RuntimeError(f"piper boom at {target_idx}")
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(24000)
                    w.writeframes(b"\x00\x00" * 16)

            return _FakePiperVoice

        class _FakeSynCfg:
            def __init__(self, length_scale: float = 1.0) -> None:
                self.length_scale = length_scale

        monkeypatch.setitem(
            sys.modules,
            "piper",
            types.SimpleNamespace(PiperVoice=_make_piper_cls(calls, fail_idx), SynthesisConfig=_FakeSynCfg),
        )
        monkeypatch.setattr(say, "play_command", lambda path, _speed=1.0: ["true", path])
        monkeypatch.setattr(say.subprocess, "Popen", lambda *_a, **_kw: _FakeProc())
        monkeypatch.setattr(say, "speak_system", lambda job, _report, _fb=fallback_jobs: _fb.append(job))

        err_box: list[BaseException] = []

        def _run(target_idx: int = fail_idx, errors: list[BaseException] = err_box) -> None:
            try:
                say.speak(
                    {
                        "job": f"piper-{target_idx}",
                        "sentences": ["first sentence", "second sentence"],
                        "voice": "piper:testpack",
                        "speed": 1.0,
                    }
                )
            except BaseException as exc:
                errors.append(exc)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout=5.0)
        assert not t.is_alive(), f"say.speak(piper) deadlocked on sentence {fail_idx}"
        assert err_box == []
        assert len(fallback_jobs) == 1
        assert fallback_jobs[0]["voice"].startswith("system:")
        now_data = json.loads(now_path.read_text(encoding="utf-8"))
        assert now_data["done"] is True
        assert now_data["pid"] is None
        assert not (state_dir / f"job-piper-{fail_idx}.pid").exists()
        assert wake.is_tts_playing() is False

    # Gemini exception also falls back cleanly and clears now.json
    say.stopping.clear()
    gem_fallbacks: list[dict] = []
    monkeypatch.setattr(
        say.bifrost_common, "gemini_tts", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("gem boom"))
    )
    monkeypatch.setattr(say, "speak_system", lambda job, _report: gem_fallbacks.append(job))
    t_gem = threading.Thread(
        target=lambda: say.speak({"job": "gem-0", "sentences": ["hello"], "voice": "gemini:Kore", "speed": 1.0}),
        daemon=True,
    )
    t_gem.start()
    t_gem.join(timeout=5.0)
    assert not t_gem.is_alive()
    assert len(gem_fallbacks) == 1
    assert json.loads(now_path.read_text(encoding="utf-8"))["done"] is True

    # Blocked synthesis unblocks promptly when stopping is set
    say.stopping.clear()
    release = threading.Event()

    def _blocked_synth(_i: int, _s: str, _tmp: str) -> str:
        release.wait(timeout=5.0)
        return "/tmp/never.wav"

    def _stop_soon() -> None:
        time.sleep(0.05)
        say.stopping.set()

    stopper = threading.Thread(target=_stop_soon, daemon=True)
    stopper.start()
    t0 = time.monotonic()
    try:
        say._play_queued_tts(["one"], _blocked_synth, play_speed=1.0, report=lambda _i: None)
    finally:
        release.set()
        stopper.join(timeout=1.0)
        say.stopping.clear()
    elapsed = time.monotonic() - t0
    assert elapsed < 0.5, f"expected stopping to unblock within 0.5s, got {elapsed:.2f}s"


def test_read_last_input_file_and_symlink_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-136: read_last.py supports --input-file and rejects symlinks and directories."""
    import subprocess

    script = BIN_DIR / "read_last.py"
    in_file = tmp_path / "scrollback.txt"
    in_file.write_text("Assistant reply: build succeeded and all checks pass.\n", encoding="utf-8")

    iso_env = {"PATH": "", "HOME": str(tmp_path), "HERDR_VOICE_HOME": str(tmp_path / "vh")}
    ok = subprocess.run(
        [sys.executable, str(script), "--input-file", str(in_file)],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=iso_env,
        timeout=15,
    )
    assert ok.returncode == 0, ok.stderr
    parsed = json.loads(ok.stdout)
    assert "build succeeded" in parsed["full"]

    if sys.platform != "win32":
        link_path = tmp_path / "link.txt"
        link_path.symlink_to(in_file)
        bad_link = subprocess.run(
            [sys.executable, str(script), "--input-file", str(link_path)],
            capture_output=True,
            text=True,
            check=False,
            cwd=tmp_path,
            env=iso_env,
            timeout=15,
        )
        assert bad_link.returncode == 2
        assert "failed to open input file" in bad_link.stderr

    bad_dir = subprocess.run(
        [sys.executable, str(script), "--input-file", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env=iso_env,
        timeout=15,
    )
    assert bad_dir.returncode == 2


def test_listen_session_cancel_prevents_orphan_and_scopes_to_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-135: session-scoped cancel stops pre-spawn races without killing a newer recording."""
    listen = _load_mod("listen")
    state_dir = tmp_path / "state"
    monkeypatch.setattr(listen, "STATE", str(state_dir))
    monkeypatch.setattr(listen, "WAV", str(state_dir / "recording.wav"))
    monkeypatch.setattr(listen, "PID", str(state_dir / "recording.pid"))
    monkeypatch.setattr(listen, "SESSION", str(state_dir / "recording.session"))
    monkeypatch.setattr(listen, "CANCELED_SESSIONS", str(state_dir / "canceled-sessions.json"))
    monkeypatch.setattr(listen, "LOCK", str(state_dir / "listen.lock"))

    spawned: list[list[str]] = []
    killed: list[tuple[int, int]] = []

    class _FakeProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid

    pids = iter([1001, 1002])

    def _fake_popen(cmd, **_kw):
        spawned.append(list(cmd))
        return _FakeProc(next(pids))

    monkeypatch.setattr(listen, "recorder", lambda: (["ffmpeg", "-i", "mic"], "Built-in"))
    monkeypatch.setattr(listen.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(
        listen.os,
        "kill",
        lambda pid, sig: killed.append((pid, sig)) if sig != 0 else (_ for _ in ()).throw(ProcessLookupError()),
    )

    # Cancel arrives before start finishes device discovery -> must NOT spawn ffmpeg
    listen.cancel(session="s1")
    listen.start(session="s1")
    assert spawned == []
    assert not (state_dir / "recording.pid").exists()

    # Start s2, then late cancel for s1 MUST NOT kill s2
    listen.start(session="s2")
    assert len(spawned) == 1
    assert (state_dir / "recording.pid").read_text(encoding="utf-8") == "1001"
    listen.cancel(session="s1")
    assert killed == []
    assert (state_dir / "recording.pid").exists()

    # Matching cancel for s2 stops PID 1001 and cleans state files
    listen.cancel(session="s2")
    assert len(killed) == 1 and killed[0][0] == 1001
    assert not (state_dir / "recording.pid").exists()
    assert not (state_dir / "recording.session").exists()


def test_uninstall_scripts_guard_unmarked_home_and_symlink_targets(tmp_path: Path) -> None:
    """C-141: install.ps1 -Uninstall and uninstall.sh refuse unsafe HERDR_VOICE_HOME paths."""
    import os
    import shutil
    import subprocess

    fake_home = tmp_path / "home"
    herdr_home = tmp_path / "herdr"
    (herdr_home / "mods" / "voice-agent").mkdir(parents=True)
    fake_home.mkdir()

    unmarked = tmp_path / "user-docs"
    unmarked.mkdir()
    sentinel = unmarked / "important.txt"
    sentinel.write_text("keep-me", encoding="utf-8")

    marked = tmp_path / "voice-install"
    (marked / "bin").mkdir(parents=True)
    (marked / "bin" / "say.py").write_text("# marker\n", encoding="utf-8")

    link_target = tmp_path / "voice-link"
    if sys.platform != "win32":
        link_target.symlink_to(marked)

    base_env = {**os.environ, "HOME": str(fake_home), "USERPROFILE": str(fake_home), "HERDR_APP_HOME": str(herdr_home)}

    # POSIX uninstall.sh checks
    if sys.platform != "win32":
        uninst_sh = REPO_ROOT / "plugins" / "voice-agent" / "uninstall.sh"
        for bad in (unmarked, fake_home, link_target):
            res = subprocess.run(
                ["bash", str(uninst_sh)],
                env={**base_env, "HERDR_VOICE_HOME": str(bad)},
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            assert res.returncode != 0, f"expected refusal for {bad}"
        assert sentinel.read_text(encoding="utf-8") == "keep-me"
        assert (herdr_home / "mods" / "voice-agent").is_dir()

        ok_sh = subprocess.run(
            ["bash", str(uninst_sh)],
            env={**base_env, "HERDR_VOICE_HOME": str(marked)},
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert ok_sh.returncode == 0, ok_sh.stderr
        assert not marked.exists()
        assert not (herdr_home / "mods" / "voice-agent").exists()

    # Windows install.ps1 -Uninstall checks via pwsh
    pwsh = shutil.which("pwsh")
    if pwsh is not None:
        install_ps1 = REPO_ROOT / "plugins" / "voice-agent" / "install.ps1"
        (herdr_home / "mods" / "voice-agent").mkdir(parents=True, exist_ok=True)
        bad_targets = [unmarked, fake_home]
        if link_target.is_symlink():
            bad_targets.append(link_target)
        (marked / "bin").mkdir(parents=True, exist_ok=True)
        (marked / "bin" / "say.py").write_text("# marker\n", encoding="utf-8")

        for bad in bad_targets:
            res = subprocess.run(
                [pwsh, "-NoProfile", "-File", str(install_ps1), "-Uninstall"],
                env={**base_env, "HERDR_VOICE_HOME": str(bad)},
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            assert res.returncode != 0, f"install.ps1 -Uninstall must refuse {bad}: stdout={res.stdout}"
        assert sentinel.read_text(encoding="utf-8") == "keep-me"
        assert (herdr_home / "mods" / "voice-agent").is_dir()

        ok_ps = subprocess.run(
            [pwsh, "-NoProfile", "-File", str(install_ps1), "-Uninstall"],
            env={**base_env, "HERDR_VOICE_HOME": str(marked)},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert ok_ps.returncode == 0, f"stdout={ok_ps.stdout}\nstderr={ok_ps.stderr}"
        assert not marked.exists()
        assert not (herdr_home / "mods" / "voice-agent").exists()


def test_find_google_direct_key_honors_allow_dotenv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#163: cwd .env cannot inject Google keys without HERDR_VOICE_ALLOW_DOTENV=1."""
    bc = _load_mod("bifrost_common")
    _reset_voice_env(tmp_path, monkeypatch)
    repo = tmp_path / "untrusted"
    repo.mkdir()
    (repo / ".env").write_text("GEMINI_API_KEY=dotenv-gem-key\nGOOGLE_API_KEY=dotenv-google-key\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    assert bc.find_google_direct_key() is None

    monkeypatch.setenv("HERDR_VOICE_ALLOW_DOTENV", "1")
    assert bc.find_google_direct_key() == "dotenv-gem-key"

    monkeypatch.setenv("GOOGLE_API_KEY", "env-google-key")
    assert bc.find_google_direct_key() == "env-google-key"

    monkeypatch.setenv("GEMINI_API_KEY", "env-gem-key")
    assert bc.find_google_direct_key() == "env-gem-key"


def test_find_pi_bifrost_url_precedence_and_malformed_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-094: _find_pi_bifrost_url preserves source precedence and ignores malformed entries."""
    bc = _load_mod("bifrost_common")
    fake_home, _voice_data = _reset_voice_env(tmp_path, monkeypatch)
    pi_dir = fake_home / ".pi" / "agent"
    pi_dir.mkdir(parents=True)

    # Malformed / non-dict files must degrade cleanly to None
    (pi_dir / "auth.json").write_text("{bad json", encoding="utf-8")
    (pi_dir / "models.json").write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
    (pi_dir / "models-store.json").write_text(json.dumps({"providers": {"bifrost": "bad"}}), encoding="utf-8")
    (pi_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bifrost": {"url": "ftp://invalid"}}}), encoding="utf-8"
    )
    assert bc._find_pi_bifrost_url() is None

    # mcp.json fallback
    (pi_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"bifrost": {"url": "https://mcp.example/path"}}}),
        encoding="utf-8",
    )
    assert bc._find_pi_bifrost_url() == "https://mcp.example"

    # models-store.json overrides mcp.json
    (pi_dir / "models-store.json").write_text(
        json.dumps({"providers": {"bifrost-openai": {"baseUrl": "https://store.example/v1"}}}),
        encoding="utf-8",
    )
    assert bc._find_pi_bifrost_url() == "https://store.example"

    # models.json overrides models-store.json
    (pi_dir / "models.json").write_text(
        json.dumps({"providers": {"bifrost": {"baseUrl": "https://models.example/v1"}}}),
        encoding="utf-8",
    )
    assert bc._find_pi_bifrost_url() == "https://models.example"

    # auth.json overrides models.json and honors baseUrl > base_url > url order
    (pi_dir / "auth.json").write_text(
        json.dumps({"bifrost": {"url": "https://auth-url.example", "base_url": "https://auth-snake.example"}}),
        encoding="utf-8",
    )
    assert bc._find_pi_bifrost_url() == "https://auth-snake.example"

    (pi_dir / "auth.json").write_text(
        json.dumps({"bifrost": {"baseUrl": "https://auth-camel.example", "base_url": "https://auth-snake.example"}}),
        encoding="utf-8",
    )
    assert bc._find_pi_bifrost_url() == "https://auth-camel.example"
