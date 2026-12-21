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
            def wait(self, timeout=None) -> int:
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


def test_streaming_agc_boosts_quiet_speech_gates_noise_and_soft_limits() -> None:
    import math
    import struct

    wake = _load_mod("wake")

    def _tone_chunk(amp: float, freq: float = 440.0) -> bytes:
        vals = [int(max(-32768, min(32767, amp * math.sin(2.0 * math.pi * freq * i / 16000)))) for i in range(1600)]
        return struct.pack("<1600h", *vals)

    # Stationary quiet noise floor (~110 RMS): gain stays near 1.0, no runaway boost
    agc = wake.StreamingAGC(noise_init=120.0)
    noise_chunk = _tone_chunk(155.0)  # RMS ~ 110
    gains = []
    for _ in range(30):
        _floats, _rms, g = agc.process(noise_chunk)
        gains.append(g)
    assert max(gains) < 1.05
    assert 90.0 <= agc.noise_rms <= 130.0

    # Quiet arm's-length speech (~500 RMS) gets boosted toward ~4000-5000 RMS
    quiet_speech = _tone_chunk(707.0)  # RMS ~ 500
    for _ in range(8):
        floats, raw_rms, g = agc.process(quiet_speech)
    out_rms = math.sqrt(sum((x * 32768.0) ** 2 for x in floats) / len(floats))
    assert 480.0 <= raw_rms <= 520.0
    assert 7.0 <= g <= 10.0
    assert 3500.0 <= out_rms <= 5200.0

    # Holdover keeps gain up across a brief inter-syllable quiet frame
    held_g = agc.process(noise_chunk)[2]
    assert held_g > 6.0

    # Very loud signal hits soft limiter cleanly without hard clipping past [-1.0, 1.0]
    loud_agc = wake.StreamingAGC()
    loud_chunk = _tone_chunk(32500.0)
    loud_floats, _r, loud_g = loud_agc.process(loud_chunk)
    assert loud_g == pytest.approx(1.0)
    assert max(abs(x) for x in loud_floats) < 1.0
    assert max(abs(x) for x in loud_floats) > 0.85


def test_wake_phrases_ok_herdr_aliases_and_test_wav_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    ws = _load_mod("wake_setup")
    wake = _load_mod("wake")

    assert ws.expand_wake_phrases("ok herdr") == ["okay herder", "ok herder", "okay herdr", "ok herdr"]
    assert ws.expand_wake_phrases("Okay Herder") == ["okay herder", "ok herder"]
    assert ws.strip_wake_prefix("Ok Herdr, run tests", ["ok herdr"]) == "run tests"
    assert ws.strip_wake_prefix("Okay Herder: check status", ["ok herdr"]) == "check status"
    assert ws.strip_wake_prefix("Hey Herdr! hello", ["hey herdr"]) == "hello"

    aliases = ws.kws_keyword_aliases(["ok herdr"])
    assert "okay herder" in aliases and "ok herder" in aliases and "ok herdr" in aliases
    assert "ok harder" not in aliases and "ok header" not in aliases and "ok herd her" not in aliases

    # test_wav must write keywords to a temp directory and never clobber live wake-keywords.txt
    live_kw = tmp_path / "wake-keywords.txt"
    live_kw.write_text("SENTINEL @KEEP_ME\n", encoding="utf-8")
    monkeypatch.setattr(wake, "WAKE_KEYWORDS", str(live_kw))
    seen_kw_paths: list[str] = []

    class _FakeStream:
        def accept_waveform(self, _sr: int, _floats: list[float]) -> None:
            pass

    class _FakeKws:
        def __init__(self, **kw) -> None:
            seen_kw_paths.append(kw["keywords_file"])

        def create_stream(self) -> _FakeStream:
            return _FakeStream()

        def is_ready(self, _stream) -> bool:
            return False

    monkeypatch.setattr(
        wake.wake_setup,
        "model_files",
        lambda _m=None: {"tokens": "t", "bpe": "b", "encoder": "e", "decoder": "d", "joiner": "j"},
    )
    monkeypatch.setattr(
        wake.wake_setup,
        "write_keywords_file",
        lambda phrases, _m, out_path: (Path(out_path).write_text("tmp\n"), ws.expand_wake_phrases(", ".join(phrases)))[
            1
        ],
    )
    monkeypatch.setitem(sys.modules, "sherpa_onnx", types.SimpleNamespace(KeywordSpotter=_FakeKws))

    wav_file = tmp_path / "clip.wav"
    with wave.open(str(wav_file), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 3200)

    res = wake.test_wav(str(wav_file), "ok herdr", 0.15, do_transcribe=False)
    assert res["detected"] is False
    assert "noise_rms" in res and "gain" in res
    assert seen_kw_paths and seen_kw_paths[0] != str(live_kw)
    assert live_kw.read_text(encoding="utf-8") == "SENTINEL @KEEP_ME\n"


def test_wake_log_bounded_permissions_and_ffmpeg_stderr_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import collections
    import os
    import stat
    import threading

    wake = _load_mod("wake")
    log_path = tmp_path / "wake.log"
    monkeypatch.setattr(wake, "STATE", str(tmp_path))
    monkeypatch.setattr(wake, "WAKE_LOG", str(log_path))

    for i in range(215):
        wake.log_event("health", seq=i, noise_rms=110.0)

    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == wake.MAX_LOG_LINES
    assert json.loads(lines[0])["seq"] == 15
    assert json.loads(lines[-1])["seq"] == 214
    if sys.platform != "win32":
        mode = stat.S_IMODE(os.stat(log_path).st_mode)
        assert mode == 0o600

    # ffmpeg stderr drain + unexpected exit logging
    tail: collections.deque[str] = collections.deque(maxlen=wake.STDERR_TAIL_LINES)
    fake_stderr = io.BytesIO(b"avfoundation: device denied\nInput/output error\n")
    t = threading.Thread(target=wake._drain_stderr, args=(fake_stderr, tail))
    t.start()
    t.join(timeout=2.0)

    class _ExitedProc:
        def poll(self) -> int:
            return 1

    wake.stopping.clear()
    wake._log_ffmpeg_exit(_ExitedProc(), tail, t, "MacBook Pro Microphone")
    last = json.loads(log_path.read_text(encoding="utf-8").splitlines()[-1])
    assert last["event"] == "ffmpeg_exit"
    assert last["returncode"] == 1
    assert "device denied" in last["stderr_tail"]

    # start_daemon directs stderr to dedicated wake-stderr.log (0600), unaffected by wake.log os.replace()
    stderr_log = tmp_path / "wake-stderr.log"
    monkeypatch.setattr(wake, "WAKE_STDERR_LOG", str(stderr_log))
    py_fake = tmp_path / "python"
    py_fake.write_text("", encoding="utf-8")
    monkeypatch.setattr(wake.wake_setup, "venv_python", lambda: str(py_fake))
    monkeypatch.setattr(wake.wake_setup, "model_files", lambda: {"tokens": "t"})
    monkeypatch.setattr(wake.wake_setup, "has_sherpa", lambda _p: True)
    monkeypatch.setattr(wake, "stop_daemon", lambda: False)
    captured_kw: dict = {}

    class _FakePopen:
        pid = 4321

    def _capture_popen(_cmd, **kw):
        captured_kw.update(kw)
        os.write(kw["stderr"], b"early stderr line\n")
        return _FakePopen()

    monkeypatch.setattr(wake.subprocess, "Popen", _capture_popen)
    start_res = wake.start_daemon("ok herdr", 0.15, False)
    assert start_res["ok"] is True
    assert isinstance(captured_kw["stderr"], int)
    assert stderr_log.is_file()
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(stderr_log).st_mode) == 0o600
    inode_before = os.stat(stderr_log).st_ino
    wake.log_event("daemon_start", pid=4321)
    assert os.stat(stderr_log).st_ino == inode_before
    assert "early stderr line" in stderr_log.read_text(encoding="utf-8")


def _sample_roster() -> dict:
    return {
        "updated_at": 1797866000000,
        "default_target": "jls-dev-01/t25w",
        "agents": [
            {
                "address": "jls-dev-01/t25w",
                "code": "Alpha",
                "space_name": "herdr-app",
                "tab_name": "1",
                "program": "Antigravity",
            },
            {
                "address": "t10c",
                "code": "TLC",
                "space_name": "pokerwithfriends",
                "tab_name": "1",
                "program": "pi",
            },
            {
                "address": "t22k",
                "code": "Echo",
                "space_name": "docs",
                "tab_name": "2",
                "program": "claude",
            },
        ],
    }


def test_voice_routing_deterministic_parser_and_safety_invariants() -> None:
    vr = _load_mod("voice_routing")
    roster = _sample_roster()
    wakes = ["ok herdr", "hey herdr"]

    # Active callsign + command (including spaced and dotted acronyms)
    r1 = vr.parse_transcript_route("Ok Herdr, TLC, unzip the file", roster, wakes)
    assert r1["route_status"] == "matched"
    assert r1["action"] == "send"
    assert r1["target_address"] == "t10c"
    assert r1["target_code"] == "TLC"
    assert r1["text"] == "unzip the file"

    r2 = vr.parse_transcript_route("Ok Herdr T L C unzip the file", roster, wakes)
    assert r2["route_status"] == "matched" and r2["target_address"] == "t10c" and r2["text"] == "unzip the file"

    r3 = vr.parse_transcript_route("T.L.C. check status", roster, wakes)
    assert r3["route_status"] == "matched" and r3["target_address"] == "t10c" and r3["text"] == "check status"

    # Focus and select actions
    r_focus = vr.parse_transcript_route("Ok Herdr focus Alpha", roster, wakes)
    assert r_focus["route_status"] == "matched" and r_focus["action"] == "focus"
    assert r_focus["target_address"] == "jls-dev-01/t25w" and r_focus["text"] == ""

    r_sel = vr.parse_transcript_route("select TLC", roster, wakes)
    assert r_sel["route_status"] == "matched" and r_sel["action"] == "select" and r_sel["target_address"] == "t10c"

    r_standalone = vr.parse_transcript_route("Ok Herdr Alpha.", roster, wakes)
    assert r_standalone["route_status"] == "matched" and r_standalone["action"] == "select"

    r_tell = vr.parse_transcript_route("tell Echo to stop", roster, wakes)
    assert r_tell["route_status"] == "matched" and r_tell["action"] == "send"
    assert r_tell["target_address"] == "t22k" and r_tell["text"] == "stop"

    # Unmatched attempted targets must refuse safely
    for utterance in (
        "Ok Herdr B L C, unzip the file",
        "B.L.C. run tests",
        "XYZ, unzip the file",
        "focus Charlie",
        "select Bravo",
        "tell Delta to stop",
        "window Foo check logs",
        "Charlie, run tests",
    ):
        ru = vr.parse_transcript_route(utterance, roster, wakes)
        assert ru["route_status"] == "unmatched", utterance
        assert ru["text"] == "" and ru["target_address"] is None and ru["target_code"] is None

    # Normal prompts must stay default (avoid false refusals)
    for normal in (
        "Ok Herdr run the tests",
        "show me the diff",
        "tell me the status",
        "UI looks broken",
        "API returns 500",
        "to the point please",
        "focus on the failing test",
    ):
        rn = vr.parse_transcript_route(normal, roster, wakes)
        assert rn["route_status"] == "default", normal
        assert rn["action"] == "send" and rn["target_address"] is None

    # Hallucinated code, forged target_address, address-as-code, and low confidence -> unmatched
    bad_hallucinated = vr.resolve_routed_speech(
        {
            "raw_text": "BLC unzip",
            "command": "unzip",
            "action": "send",
            "target_attempted": True,
            "target_heard": "BLC",
            "matched_code": "BLC",
            "target_address": "evil/t99",
            "confidence": 0.99,
        },
        roster,
        wakes,
    )
    assert bad_hallucinated["route_status"] == "unmatched"
    assert bad_hallucinated["target_address"] is None and bad_hallucinated["text"] == ""

    addr_as_code = vr.resolve_routed_speech(
        {
            "raw_text": "t10c unzip",
            "command": "unzip",
            "action": "send",
            "target_attempted": True,
            "target_heard": "t10c",
            "matched_code": "t10c",
            "confidence": 0.95,
        },
        roster,
        wakes,
    )
    assert addr_as_code["route_status"] == "unmatched" and addr_as_code["target_address"] is None

    low_conf = vr.resolve_routed_speech(
        {
            "raw_text": "TLC unzip",
            "command": "unzip",
            "action": "send",
            "target_attempted": True,
            "target_heard": "TLC",
            "matched_code": "TLC",
            "confidence": 0.65,
        },
        roster,
        wakes,
    )
    assert low_conf["route_status"] == "unmatched" and low_conf["confidence"] == 0.65 and low_conf["text"] == ""

    # Forged target_address on a valid code is ignored in favor of roster address
    forged_ok = vr.resolve_routed_speech(
        {
            "raw_text": "Ok Herdr TLC unzip it",
            "command": "Ok Herdr unzip it",
            "action": "send",
            "target_attempted": True,
            "target_heard": "T L C",
            "matched_code": "t l c",
            "target_address": "evil/t99",
            "confidence": 0.91,
        },
        roster,
        wakes,
    )
    assert forged_ok["route_status"] == "matched"
    assert forged_ok["target_address"] == "t10c"
    assert forged_ok["target_code"] == "TLC"
    assert forged_ok["text"] == "unzip it"

    # Gemini false-negative safety net catches missed active callsign or spaced acronym
    missed_hit = vr.resolve_routed_speech(
        {
            "raw_text": "Ok Herdr TLC, unzip the file",
            "command": "TLC, unzip the file",
            "action": "send",
            "target_attempted": False,
            "target_heard": None,
            "matched_code": None,
            "confidence": 0.9,
        },
        roster,
        wakes,
    )
    assert missed_hit["route_status"] == "matched" and missed_hit["target_address"] == "t10c"
    assert missed_hit["text"] == "unzip the file"


def test_gemini_transcribe_routed_listen_stop_and_wake_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import struct

    bc = _load_mod("bifrost_common")
    listen = _load_mod("listen")
    wake = _load_mod("wake")

    roster = _sample_roster()
    monkeypatch.setattr(
        bc, "resolve_gemini_route", lambda: ("https://gw.example/genai/v1beta", {"Authorization": "Bearer k"})
    )

    # 1. Single-call fenced JSON response routes cleanly
    seen_calls: list[dict] = []

    def _fake_post_json(url, body, headers, timeout=45):
        seen_calls.append({"url": url, "body": body})
        reply = json.dumps(
            {
                "raw_text": "Ok Herdr TLC unzip the file",
                "command": "unzip the file",
                "action": "send",
                "target_attempted": True,
                "target_heard": "TLC",
                "matched_code": "TLC",
                "confidence": 0.93,
            }
        )
        return {"candidates": [{"content": {"parts": [{"text": f"```json\n{reply}\n```"}]}}]}

    monkeypatch.setattr(bc, "_post_json", _fake_post_json)
    routed = bc.gemini_transcribe_routed(b"RIFF" + b"\x00" * 6000, roster, wake_phrases=["ok herdr"])
    assert len(seen_calls) == 1
    prompt_text = seen_calls[0]["body"]["contents"][0]["parts"][1]["text"]
    assert "TLC (space: pokerwithfriends)" in prompt_text
    assert routed["route_status"] == "matched"
    assert routed["target_address"] == "t10c"
    assert routed["text"] == "unzip the file"

    # 2. Non-JSON plain-text Gemini output falls back to deterministic parser
    monkeypatch.setattr(
        bc,
        "_post_json",
        lambda *_a, **_kw: {"candidates": [{"content": {"parts": [{"text": "B L C, unzip the file"}]}}]},
    )
    fallback = bc.gemini_transcribe_routed(b"RIFF" + b"\x00" * 6000, roster, wake_phrases=["ok herdr"])
    assert fallback["route_status"] == "unmatched" and fallback["target_heard"] == "B L C"

    # 3. Empty/missing roster preserves backwards-compatible default transcription
    monkeypatch.setattr(bc, "gemini_transcribe", lambda *_a, **_kw: "Ok Herdr run tests")
    no_roster = bc.gemini_transcribe_routed(b"RIFF" + b"\x00" * 6000, None, wake_phrases=["ok herdr"])
    assert no_roster["route_status"] == "default"
    assert no_roster["text"] == "run tests"
    assert no_roster["target_address"] is None

    # 4. listen.stop() emits full routed JSON (with empty-roster fallback)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    wav_path = state_dir / "recording.wav"
    wav_path.write_bytes(b"RIFF" + b"\x00" * 6000)
    monkeypatch.setattr(listen, "STATE", str(state_dir))
    monkeypatch.setattr(listen, "WAV", str(wav_path))
    monkeypatch.setattr(listen, "LOCK", str(state_dir / "listen.lock"))
    monkeypatch.setattr(listen, "ROSTER", str(state_dir / "roster.json"))
    monkeypatch.setattr(listen, "end_recording", lambda _sig: True)
    monkeypatch.setenv("HERDR_VOICE_STT_ENGINE", "bifrost")

    monkeypatch.setattr(listen.bifrost_common, "gemini_transcribe", lambda *_a, **_kw: "Ok Herdr run tests")
    cap_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", cap_buf)
    listen.stop()
    stop_payload = json.loads(cap_buf.getvalue())
    assert stop_payload["route_status"] == "default"
    assert stop_payload["text"] == "Ok Herdr run tests"

    # 5. wake._handle_wake_hit() emits transcript, unmatched, select, and empty payloads
    events: list[tuple[str, dict | None]] = []
    monkeypatch.setattr(wake, "play_chime", lambda: None)
    monkeypatch.setattr(wake, "WAKE_LOG", str(state_dir / "wake.log"))
    loud = struct.pack("<h", 4000) * wake.CHUNK_SAMPLES
    quiet = struct.pack("<h", 20) * wake.CHUNK_SAMPLES

    class _FakeProc:
        stdout = io.BytesIO(loud * 5 + quiet * 20)

    wake.stopping.clear()
    monkeypatch.setattr(
        wake.listen,
        "transcribe_wav_bytes_routed",
        lambda *_a, **_kw: {
            "text": "",
            "raw_text": "BLC unzip",
            "route_status": "unmatched",
            "action": "send",
            "target_address": None,
            "target_code": None,
            "target_heard": "BLC",
            "confidence": 0.35,
        },
    )
    wake._handle_wake_hit(
        _FakeProc(),
        "OK_HERDER",
        [quiet],
        110.0,
        600.0,
        7.5,
        ["ok herdr"],
        lambda st, ex=None, force=False: events.append((st, ex)),
    )
    final_ev = events[-1][1]
    assert final_ev is not None and final_ev["kind"] == "unmatched"
    assert final_ev["route_status"] == "unmatched" and final_ev["target_heard"] == "BLC"

    events.clear()
    _FakeProc.stdout = io.BytesIO(loud * 5 + quiet * 20)
    monkeypatch.setattr(
        wake.listen,
        "transcribe_wav_bytes_routed",
        lambda *_a, **_kw: {
            "text": "",
            "raw_text": "select TLC",
            "route_status": "matched",
            "action": "select",
            "target_address": "t10c",
            "target_code": "TLC",
            "target_heard": "TLC",
            "confidence": 0.94,
        },
    )
    wake._handle_wake_hit(
        _FakeProc(),
        "OK_HERDER",
        [quiet],
        110.0,
        600.0,
        7.5,
        ["ok herdr"],
        lambda st, ex=None, force=False: events.append((st, ex)),
    )
    sel_ev = events[-1][1]
    assert sel_ev is not None and sel_ev["kind"] == "transcript"
    assert sel_ev["action"] == "select" and sel_ev["target_address"] == "t10c"

    events.clear()
    _FakeProc.stdout = io.BytesIO(quiet * 60)
    wake._handle_wake_hit(
        _FakeProc(),
        "OK_HERDER",
        [quiet],
        110.0,
        600.0,
        7.5,
        ["ok herdr"],
        lambda st, ex=None, force=False: events.append((st, ex)),
    )
    empty_ev = events[-1][1]
    assert empty_ev is not None and empty_ev["kind"] == "empty"


def test_agc_noise_floor_unlatch_and_short_quiet_vad() -> None:
    import random
    import struct

    ws = _load_mod("wake_setup")
    wake = _load_mod("wake")
    rng = random.Random(7)

    def _noise_chunk(sigma: float) -> bytes:
        vals = [max(-32767, min(32767, int(rng.gauss(0.0, sigma)))) for _ in range(wake.CHUNK_SAMPLES)]
        return struct.pack(f"<{len(vals)}h", *vals)

    # 1. Stationary 250 RMS noise must adapt noise_rms up and release gain near 1.0x
    agc_250 = ws.StreamingAGC()
    for _ in range(80):
        agc_250.process(_noise_chunk(250.0))
    assert agc_250.noise_rms >= 210.0
    assert agc_250.gain < 2.0

    # capture_until_silence must NOT hang for 30s even if invoked with stale noise_rms=120
    c250 = [_noise_chunk(250.0) for _ in range(wake.MAX_CAPTURE_CHUNKS)]
    it = iter(c250)
    cap_250 = wake.capture_until_silence(lambda: next(it, b""), c250[:4], 120.0, chime_grace_chunks=2)
    assert len(cap_250) / (wake.SAMPLE_RATE * 2) < 6.0

    # 2. Fan spin-up (100 -> 210 RMS) adapts cleanly and endpoints promptly
    agc_fan = ws.StreamingAGC()
    for _ in range(20):
        agc_fan.process(_noise_chunk(100.0))
    for _ in range(80):
        agc_fan.process(_noise_chunk(210.0))
    assert agc_fan.noise_rms >= 180.0
    assert agc_fan.gain < 2.0
    cfan = [_noise_chunk(210.0) for _ in range(wake.MAX_CAPTURE_CHUNKS)]
    it_fan = iter(cfan)
    cap_fan = wake.capture_until_silence(
        lambda: next(it_fan, b""), [_noise_chunk(100.0)] * 4, 99.6, chime_grace_chunks=2
    )
    assert len(cap_fan) / (wake.SAMPLE_RATE * 2) < 6.0

    # 3. Modulated speech over 100 RMS floor must NOT pull noise_rms upward
    agc_sp = ws.StreamingAGC()
    for _ in range(20):
        agc_sp.process(_noise_chunk(100.0))
    for i in range(40):
        amp = 2200.0 if (i % 4 < 2) else 100.0
        agc_sp.process(_noise_chunk(amp))
    assert agc_sp.noise_rms < 140.0

    # 4. Short quiet command whose onset lands in preroll[-1] captures cleanly when chime_grace_chunks=0
    def _const(amp: int) -> bytes:
        return struct.pack("<h", amp) * wake.CHUNK_SAMPLES

    short_chunks = [_const(380), _const(110)] + [_const(0)] * 20
    it_s = iter(short_chunks)
    cap_short = wake.capture_until_silence(lambda: next(it_s, b""), [_const(500)], 85.0, chime_grace_chunks=0)
    assert len(cap_short) > 0


def test_routing_dev_prompts_empty_cmd_clipped_wake_and_hyphen_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vr = _load_mod("voice_routing")
    listen = _load_mod("listen")
    roster = _sample_roster()
    roster["agents"].append(
        {"address": "t99d", "code": "Dev-1", "space_name": "dev", "tab_name": "1", "program": "claude"}
    )
    wakes = ["ok herdr", "hey herdr"]

    normal_dev_prompts = (
        "Window resize is laggy",
        "Agent loop hangs on timeout",
        "Select distinct users from table",
        "Focus ring is missing on buttons",
        "Target branch should be main",
        "MCP server is down",
        "LLM call timed out",
        "JWT token expired",
        "SDK build failed",
        "DOM update broke layout",
        "AWS deploy failed",
        "NPM install hung",
        "PID file is stale",
        "EOF reached early",
    )
    for prompt in normal_dev_prompts:
        # Both Gemini JSON target_attempted=false AND deterministic fallback must leave these as default
        res_json = vr.resolve_routed_speech(
            {
                "raw_text": prompt,
                "command": prompt,
                "action": "send",
                "target_attempted": False,
                "target_heard": None,
                "matched_code": None,
                "confidence": 1.0,
            },
            roster,
            wakes,
        )
        assert res_json["route_status"] == "default" and res_json["text"] == prompt, prompt
        res_det = vr.parse_transcript_route(prompt, roster, wakes)
        assert res_det["route_status"] == "default" and res_det["text"] == prompt, prompt

    # Gemini target_attempted=false STILL overridden on exact active match or spaced acronym
    assert (
        vr.resolve_routed_speech(
            {
                "raw_text": "B L C, unzip the file",
                "command": "B L C, unzip the file",
                "target_attempted": False,
                "confidence": 1.0,
            },
            roster,
            wakes,
        )["route_status"]
        == "unmatched"
    )

    # Non-empty matched_code / target_heard forces target_attempted=True even if flag is false
    forced_unmatched = vr.resolve_routed_speech(
        {
            "raw_text": "BLC unzip",
            "command": "unzip",
            "target_attempted": False,
            "target_heard": "BLC",
            "matched_code": "BLC",
            "confidence": 0.9,
        },
        roster,
        wakes,
    )
    assert forced_unmatched["route_status"] == "unmatched" and forced_unmatched["text"] == ""

    # Explicit empty "command": "" from Gemini JSON must NOT resurrect raw_text
    wake_only = vr.resolve_routed_speech(
        {
            "raw_text": "Okay, heard her.",
            "command": "",
            "target_attempted": False,
            "confidence": 1.0,
        },
        roster,
        wakes,
    )
    assert wake_only["route_status"] == "default" and wake_only["text"] == ""

    # Hyphenated active callsign matches spaced spoken form
    assert vr.normalize_code_key("Dev-1") == vr.normalize_code_key("Dev 1") == "dev1"
    assert vr.normalize_code_key("TLC") == vr.normalize_code_key("T L C") == "tlc"
    dev_match = vr.parse_transcript_route("Dev 1, run tests", roster, wakes)
    assert dev_match["route_status"] == "matched" and dev_match["target_address"] == "t99d"
    assert dev_match["text"] == "run tests"

    # Clipped wake-phrase tail on pre-roll
    assert vr.strip_wake_prefix("Herder, TLC, unzip the file", ["ok herdr"]) == "TLC, unzip the file"
    assert vr.strip_wake_prefix("Herdr, run tests", ["hey herdr"]) == "run tests"
    assert vr.strip_wake_prefix("Flock is down", ["hey flock"]) == "Flock is down"
    assert vr.strip_wake_prefix("Flock, check logs", ["hey flock"]) == "check logs"

    # listen.stop() passes --phrase (and falls back to state/wake.json phrases when omitted)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    wav_path = state_dir / "recording.wav"
    wav_path.write_bytes(b"RIFF" + b"\x00" * 6000)
    (state_dir / "roster.json").write_text(json.dumps(roster), encoding="utf-8")
    (state_dir / "wake.json").write_text(json.dumps({"phrases": ["ok herdr"]}), encoding="utf-8")
    monkeypatch.setattr(listen, "STATE", str(state_dir))
    monkeypatch.setattr(listen, "WAV", str(wav_path))
    monkeypatch.setattr(listen, "LOCK", str(state_dir / "listen.lock"))
    monkeypatch.setattr(listen, "ROSTER", str(state_dir / "roster.json"))
    monkeypatch.setattr(listen, "WAKE_JSON", str(state_dir / "wake.json"))
    monkeypatch.setattr(listen, "end_recording", lambda _sig: True)
    monkeypatch.setenv("HERDR_VOICE_STT_ENGINE", "whisper")
    monkeypatch.setattr(listen, "transcribe_audio", lambda _p: "Ok Herdr, TLC, unzip the file")
    buf = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf)
    listen.stop()
    res_wake_json = json.loads(buf.getvalue())
    assert res_wake_json["route_status"] == "matched" and res_wake_json["target_address"] == "t10c"
    assert res_wake_json["text"] == "unzip the file"

    wav_path.write_bytes(b"RIFF" + b"\x00" * 6000)
    (state_dir / "wake.json").unlink()
    monkeypatch.setattr(listen, "transcribe_audio", lambda _p: "Ok Herdr, BLC, unzip the file")
    buf2 = io.StringIO()
    monkeypatch.setattr(sys, "stdout", buf2)
    listen.stop(phrase="ok herdr")
    res_cli = json.loads(buf2.getvalue())
    assert res_cli["route_status"] == "unmatched" and res_cli["target_heard"] == "BLC"


def test_wake_terminate_waits_after_kill_and_skips_exit_log_on_manual_talk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wake = _load_mod("wake")

    # _terminate_mic calls wait() after kill()
    calls: list[str] = []

    class _StubbornProc:
        def poll(self):
            return None

        def terminate(self):
            calls.append("terminate")

        def wait(self, timeout=None):
            calls.append(f"wait:{timeout}")
            if len(calls) == 2:
                raise TimeoutError("still alive")

        def kill(self):
            calls.append("kill")

    wake._mic_proc = _StubbornProc()
    wake._terminate_mic()
    assert calls == ["terminate", "wait:2", "kill", "wait:1"]

    # _daemon_loop does NOT log ffmpeg_exit on intentional manual_talk pause
    log_events: list[str] = []
    monkeypatch.setattr(wake, "log_event", lambda ev, **_kw: log_events.append(ev))
    monkeypatch.setattr(wake, "_log_ffmpeg_exit", lambda *_a: log_events.append("ffmpeg_exit"))
    monkeypatch.setattr(wake, "_terminate_mic", lambda: None)
    monkeypatch.setattr(wake, "heartbeat_stale", lambda: False)
    talk_checks = iter([False, True])
    monkeypatch.setattr(wake, "is_manual_recording", lambda: next(talk_checks, False))
    monkeypatch.setattr(wake.time, "sleep", lambda _s: wake.stopping.set())

    class _FakeMicProc:
        stdout = io.BytesIO(b"")

    class _DummyThread:
        pass

    monkeypatch.setattr(wake, "_spawn_mic", lambda: (_FakeMicProc(), "Mic", [], _DummyThread()))

    class _FakeKws:
        def reset_stream(self, _s):
            pass

    wake.stopping.clear()
    wake._daemon_loop(_FakeKws(), object(), ["ok herdr"], False, {}, lambda *_a, **_kw: None, lambda: "listening")
    assert "ffmpeg_exit" not in log_events


def _make_stub_system_player(stub_dir: Path, log_path: Path, sleep_secs: float) -> dict[str, str]:
    import os
    import stat

    stub_dir.mkdir(parents=True, exist_ok=True)
    script = (
        f"#!{sys.executable}\n"
        "import fcntl, json, os, signal, sys, time\n"
        "if sys.argv[1:] == ['-C']:\n"
        "    sys.exit(0)\n"
        "log_path = os.environ['STUB_AUDIO_LOG']\n"
        "dur = float(os.environ.get('STUB_AUDIO_SLEEP', '0.25'))\n"
        "label = sys.argv[-1]\n"
        "start = time.monotonic()\n"
        "pid_file = os.environ.get('STUB_AUDIO_PID_FILE')\n"
        "if pid_file:\n"
        "    with open(pid_file, 'a', encoding='utf-8') as pf:\n"
        "        pf.write(f'{label}:{os.getpid()}\\n')\n"
        "def _record(kind):\n"
        "    end = time.monotonic()\n"
        "    with open(log_path, 'a+', encoding='utf-8') as f:\n"
        "        fcntl.flock(f.fileno(), fcntl.LOCK_EX)\n"
        "        f.write(json.dumps({'id': label, 'start': start, 'end': end, 'pid': os.getpid(), 'kind': kind}) + '\\n')\n"
        "        f.flush()\n"
        "        fcntl.flock(f.fileno(), fcntl.LOCK_UN)\n"
        "def _on_term(*_):\n"
        "    _record('terminated')\n"
        "    sys.exit(143)\n"
        "signal.signal(signal.SIGTERM, _on_term)\n"
        "time.sleep(dur)\n"
        "_record('done')\n"
    )
    names = ("say",) if sys.platform == "darwin" else ("spd-say",)
    for name in names:
        p = stub_dir / name
        p.write_text(script, encoding="utf-8")
        os.chmod(p, stat.S_IRWXU)
    return {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "STUB_AUDIO_LOG": str(log_path),
        "STUB_AUDIO_SLEEP": str(sleep_secs),
    }


def test_say_concurrent_jobs_serialize_strictly_without_overlap(tmp_path: Path) -> None:
    import subprocess

    if sys.platform == "win32":
        pytest.skip("POSIX stub say/spd-say subprocess test")

    vh = tmp_path / "vh"
    state_dir = vh / "state"
    log_path = tmp_path / "audio.jsonl"
    env = _make_stub_system_player(tmp_path / "stubs", log_path, 0.25)
    env["HERDR_VOICE_HOME"] = str(vh)

    say_script = str(BIN_DIR / "say.py")
    job_a = json.dumps({"job": "job-a", "sentences": ["job-a"], "voice": "system:Samantha", "speed": 1.0})
    job_b = json.dumps({"job": "job-b", "sentences": ["job-b"], "voice": "system:Samantha", "speed": 1.0})

    p_a = subprocess.Popen([sys.executable, say_script, "--job", job_a], env=env)
    p_b = subprocess.Popen([sys.executable, say_script, "--job", job_b], env=env)
    assert p_a.wait(timeout=10.0) == 0
    assert p_b.wait(timeout=10.0) == 0

    events = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(events) == 2
    events.sort(key=lambda e: e["start"])
    assert {e["id"] for e in events} == {"job-a", "job-b"}
    assert events[1]["start"] >= events[0]["end"], f"overlapping playback detected: {events}"

    now_data = json.loads((state_dir / "now.json").read_text(encoding="utf-8"))
    assert now_data["done"] is True
    assert now_data["pid"] is None
    assert list(state_dir.glob("job-*.pid")) == []


def test_say_claims_now_json_before_synthesis_and_honors_pre_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import stat

    say = _load_mod("say")
    wake = _load_mod("wake")

    state_dir = tmp_path / "state"
    now_path = state_dir / "now.json"
    monkeypatch.setattr(say, "STATE", str(state_dir))
    monkeypatch.setattr(say, "NOW", str(now_path))
    monkeypatch.setattr(wake.say_mod, "NOW", str(now_path))
    say.stopping.clear()

    # 1. now.json reflects active PID and done=False BEFORE gemini_tts finishes
    seen_during_synth: list[dict] = []

    def _fake_gemini(_text: str, voice: str = "Kore", model: str | None = None):
        snap = json.loads(now_path.read_text(encoding="utf-8"))
        seen_during_synth.append({"snap": snap, "playing": wake.is_tts_playing()})
        return b"RIFF" + b"\x00" * 64, "wav"

    class _FakeProc:
        def wait(self, timeout=None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    monkeypatch.setattr(say.bifrost_common, "gemini_tts", _fake_gemini)
    monkeypatch.setattr(say, "play_command", lambda path, _speed=1.0: ["true", path])
    monkeypatch.setattr(say.subprocess, "Popen", lambda *_a, **_kw: _FakeProc())

    say.speak({"job": "synth-claim", "sentences": ["hello"], "voice": "gemini:Kore", "speed": 1.0})
    assert len(seen_during_synth) == 1
    assert seen_during_synth[0]["snap"]["job"] == "synth-claim"
    assert seen_during_synth[0]["snap"]["index"] == 0
    assert seen_during_synth[0]["snap"]["pid"] == os.getpid()
    assert seen_during_synth[0]["snap"]["done"] is False
    assert seen_during_synth[0]["playing"] is True

    final_now = json.loads(now_path.read_text(encoding="utf-8"))
    assert final_now["done"] is True
    assert final_now["pid"] is None
    assert not (state_dir / "job-synth-claim.pid").exists()

    # 2. Pre-PID-file cancel skips synthesis & player and preserves existing now.json
    sentinel = {"job": "other-active", "index": 1, "pid": 999999, "done": False}
    now_path.write_text(json.dumps(sentinel), encoding="utf-8")
    gem_called = False
    popen_called = False

    def _must_not_synth(*_a, **_kw):
        nonlocal gem_called
        gem_called = True
        return b"", "wav"

    def _must_not_popen(*_a, **_kw):
        nonlocal popen_called
        popen_called = True
        return _FakeProc()

    monkeypatch.setattr(say.bifrost_common, "gemini_tts", _must_not_synth)
    monkeypatch.setattr(say.subprocess, "Popen", _must_not_popen)

    say.stop("pre-cancel-job")
    say.speak({"job": "pre-cancel-job", "sentences": ["nope"], "voice": "gemini:Kore", "speed": 1.0})
    assert gem_called is False
    assert popen_called is False
    assert not (state_dir / "job-pre-cancel-job.pid").exists()
    assert json.loads(now_path.read_text(encoding="utf-8")) == sentinel

    canceled_path = state_dir / "say-canceled.json"
    assert "pre-cancel-job" in json.loads(canceled_path.read_text(encoding="utf-8"))
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(canceled_path).st_mode) == 0o600

    # Canceled-job history stays bounded to the last 64 IDs
    for idx in range(70):
        say._mark_job_canceled(f"j-{idx}")
    bounded = json.loads(canceled_path.read_text(encoding="utf-8"))
    assert len(bounded) == 64
    assert bounded[0] == "j-6"
    assert bounded[-1] == "j-69"


def test_say_stop_waits_for_all_jobs_cleans_player_and_preview_preempts(tmp_path: Path) -> None:
    import os
    import subprocess
    import time

    if sys.platform == "win32":
        pytest.skip("POSIX stub say/spd-say subprocess test")

    say = _load_mod("say")
    vh = tmp_path / "vh"
    state_dir = vh / "state"
    log_path = tmp_path / "audio.jsonl"
    pid_log = tmp_path / "stub-pids.txt"
    env = _make_stub_system_player(tmp_path / "stubs", log_path, 5.0)
    env["HERDR_VOICE_HOME"] = str(vh)
    env["STUB_AUDIO_PID_FILE"] = str(pid_log)
    say_script = str(BIN_DIR / "say.py")

    def _wait_until(pred, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return
            time.sleep(0.02)
        raise AssertionError("timed out waiting for condition")

    # 1. stop() (job_id=None) terminates active + queued say.py processes and leaves no orphan player
    j1 = json.dumps({"job": "active-1", "sentences": ["active-1"], "voice": "system:Samantha", "speed": 1.0})
    j2 = json.dumps({"job": "queued-2", "sentences": ["queued-2"], "voice": "system:Samantha", "speed": 1.0})
    p1 = subprocess.Popen([sys.executable, say_script, "--job", j1], env=env)
    _wait_until(
        lambda: (
            (state_dir / "now.json").is_file()
            and json.loads((state_dir / "now.json").read_text(encoding="utf-8")).get("pid") == p1.pid
        )
    )
    _wait_until(lambda: pid_log.is_file() and "active-1:" in pid_log.read_text(encoding="utf-8"))
    p2 = subprocess.Popen([sys.executable, say_script, "--job", j2], env=env)
    _wait_until(lambda: (state_dir / "job-queued-2.pid").is_file())

    # Add a stale pid file to verify stop() cleans dead job-*.pid entries
    (state_dir / "job-stale.pid").write_text("999999", encoding="utf-8")

    stop_res = subprocess.run([sys.executable, say_script, "--stop"], env=env, check=False, timeout=10.0)
    assert stop_res.returncode == 0
    assert p1.wait(timeout=1.0) is not None
    assert p2.wait(timeout=1.0) is not None
    assert not (state_dir / "job-stale.pid").exists()
    assert not (state_dir / "job-queued-2.pid").exists()
    child_pid = int(pid_log.read_text(encoding="utf-8").splitlines()[0].split(":")[1])
    with pytest.raises(ProcessLookupError):
        os.kill(child_pid, 0)

    # 2. --preview stops active job and acquires playback lock with zero overlap
    preview_log = tmp_path / "preview.jsonl"
    preview_pid_log = tmp_path / "preview-pids.txt"
    prev_env = {
        **env,
        "STUB_AUDIO_LOG": str(preview_log),
        "STUB_AUDIO_PID_FILE": str(preview_pid_log),
        "STUB_AUDIO_SLEEP": "0.35",
    }
    p_bg = subprocess.Popen(
        [
            sys.executable,
            say_script,
            "--job",
            json.dumps({"job": "bg-job", "sentences": ["bg-job"], "voice": "system:Samantha", "speed": 1.0}),
        ],
        env={**prev_env, "STUB_AUDIO_SLEEP": "5.0"},
    )
    _wait_until(
        lambda: (
            (state_dir / "now.json").is_file()
            and json.loads((state_dir / "now.json").read_text(encoding="utf-8")).get("pid") == p_bg.pid
        )
    )
    _wait_until(lambda: preview_pid_log.is_file() and "bg-job:" in preview_pid_log.read_text(encoding="utf-8"))
    p_prev = subprocess.run(
        [sys.executable, say_script, "--preview", "system:Samantha", "preview-text"],
        env=prev_env,
        check=False,
        timeout=10.0,
    )
    assert p_prev.returncode == 0
    assert p_bg.wait(timeout=1.0) is not None

    prev_events = [json.loads(line) for line in preview_log.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(prev_events) == 2
    by_id = {e["id"]: e for e in prev_events}
    assert by_id["bg-job"]["kind"] == "terminated"
    assert by_id["preview-text"]["kind"] == "done"
    assert by_id["preview-text"]["start"] >= by_id["bg-job"]["end"]

    # 3. _terminate_player escalates terminate -> wait(0.5) -> kill -> wait(0.5)
    calls: list[str] = []

    class _StubbornPlayer:
        def poll(self):
            return None

        def terminate(self):
            calls.append("terminate")

        def wait(self, timeout=None):
            calls.append(f"wait:{timeout}")
            if calls.count("kill") == 0:
                raise subprocess.TimeoutExpired(cmd="afplay", timeout=timeout or 0.5)
            return -9

        def kill(self):
            calls.append("kill")

    say._terminate_player(_StubbornPlayer())
    assert calls == ["terminate", "wait:0.5", "kill", "wait:0.5"]


def _make_stubborn_system_player(stub_dir: Path, log_path: Path, sleep_secs: float) -> dict[str, str]:
    import os
    import stat

    stub_dir.mkdir(parents=True, exist_ok=True)
    script = (
        f"#!{sys.executable}\n"
        "import fcntl, json, os, signal, sys, time\n"
        "if sys.argv[1:] == ['-C']:\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "log_path = os.environ['STUB_AUDIO_LOG']\n"
        "dur = float(os.environ.get('STUB_AUDIO_SLEEP', '5.0'))\n"
        "label = sys.argv[-1]\n"
        "pid_file = os.environ.get('STUB_AUDIO_PID_FILE')\n"
        "if pid_file:\n"
        "    with open(pid_file, 'a', encoding='utf-8') as pf:\n"
        "        pf.write(f'{label}:{os.getpid()}\\n')\n"
        "with open(log_path, 'a+', encoding='utf-8') as f:\n"
        "    fcntl.flock(f.fileno(), fcntl.LOCK_EX)\n"
        "    f.write(json.dumps({'id': label, 'pid': os.getpid(), 'start': time.monotonic()}) + '\\n')\n"
        "    f.flush()\n"
        "    fcntl.flock(f.fileno(), fcntl.LOCK_UN)\n"
        "time.sleep(dur)\n"
    )
    for name in ("say",) if sys.platform == "darwin" else ("spd-say",):
        p = stub_dir / name
        p.write_text(script, encoding="utf-8")
        os.chmod(p, stat.S_IRWXU)
    return {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "STUB_AUDIO_LOG": str(log_path),
        "STUB_AUDIO_SLEEP": str(sleep_secs),
    }


def test_say_stubborn_player_no_orphan_no_overlap_and_sigkill_cleanup(tmp_path: Path) -> None:
    import os
    import signal
    import subprocess
    import time

    if sys.platform == "win32":
        pytest.skip("POSIX SIGTERM/SIGKILL stubborn player test")

    vh = tmp_path / "vh"
    state_dir = vh / "state"
    log_path = tmp_path / "stubborn.jsonl"
    pid_log = tmp_path / "stubborn-pids.txt"
    env = _make_stubborn_system_player(tmp_path / "stubs", log_path, 10.0)
    env["HERDR_VOICE_HOME"] = str(vh)
    env["STUB_AUDIO_PID_FILE"] = str(pid_log)
    say_script = str(BIN_DIR / "say.py")

    def _wait_until(pred, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return
            time.sleep(0.02)
        raise AssertionError("timed out waiting for condition")

    # 1. Cooperative stop against SIGTERM-ignoring player exits cleanly (not SIGKILL) with no orphan
    j1 = json.dumps({"job": "stubborn-1", "sentences": ["stubborn-1"], "voice": "system:Samantha", "speed": 1.0})
    p1 = subprocess.Popen([sys.executable, say_script, "--job", j1], env=env)
    _wait_until(lambda: (state_dir / "job-stubborn-1.player.pid").is_file() and pid_log.is_file())
    child1 = int(pid_log.read_text(encoding="utf-8").splitlines()[0].split(":")[1])
    now1 = json.loads((state_dir / "now.json").read_text(encoding="utf-8"))
    assert now1["pid"] == p1.pid and now1["player_pid"] == child1 and now1["done"] is False

    t0 = time.monotonic()
    res_stop = subprocess.run([sys.executable, say_script, "--stop"], env=env, check=False, timeout=10.0)
    assert res_stop.returncode == 0
    rc1 = p1.wait(timeout=2.0)
    assert rc1 == 0, f"expected clean exit after _wait_player escalation, got {rc1}"
    assert time.monotonic() - t0 < 1.8
    with pytest.raises(ProcessLookupError):
        os.kill(child1, 0)
    assert not (state_dir / "job-stubborn-1.player.pid").exists()
    assert json.loads((state_dir / "now.json").read_text(encoding="utf-8"))["done"] is True

    # Follow-up job runs cleanly with zero live stubborn child
    j2 = json.dumps({"job": "next-2", "sentences": ["next-2"], "voice": "system:Samantha", "speed": 1.0})
    res_j2 = subprocess.run(
        [sys.executable, say_script, "--job", j2],
        env={**env, "STUB_AUDIO_SLEEP": "0.1"},
        check=False,
        timeout=10.0,
    )
    assert res_j2.returncode == 0

    # 2. Direct SIGKILL on say.py leaves orphan player + stuck now.json; stop() reaps both
    j3 = json.dumps({"job": "hardkill-3", "sentences": ["hardkill-3"], "voice": "system:Samantha", "speed": 1.0})
    p3 = subprocess.Popen([sys.executable, say_script, "--job", j3], env=env)
    _wait_until(
        lambda: (
            (state_dir / "job-hardkill-3.player.pid").is_file()
            and pid_log.is_file()
            and "hardkill-3:" in pid_log.read_text(encoding="utf-8")
        )
    )
    child3 = int(
        next(ln for ln in pid_log.read_text(encoding="utf-8").splitlines() if ln.startswith("hardkill-3:")).split(":")[
            1
        ]
    )
    os.kill(p3.pid, signal.SIGKILL)
    assert p3.wait(timeout=2.0) == -signal.SIGKILL
    assert json.loads((state_dir / "now.json").read_text(encoding="utf-8"))["done"] is False
    os.kill(child3, 0)  # orphaned before stop()

    res_cleanup = subprocess.run([sys.executable, say_script, "--stop"], env=env, check=False, timeout=10.0)
    assert res_cleanup.returncode == 0
    with pytest.raises(ProcessLookupError):
        os.kill(child3, 0)
    assert not (state_dir / "job-hardkill-3.pid").exists()
    assert not (state_dir / "job-hardkill-3.player.pid").exists()
    now_after = json.loads((state_dir / "now.json").read_text(encoding="utf-8"))
    assert now_after["done"] is True and now_after["pid"] is None and now_after["player_pid"] is None


def test_say_preview_sanitize_empty_stop_signal_safe_zombie_and_windows_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    import time

    say = _load_mod("say")

    # 1. on_term() must NOT invoke stop_system_speech() inside signal handler
    say.stopping.clear()
    term_calls: list[str] = []

    class _TermPlayer:
        def poll(self):
            return None

        def terminate(self):
            term_calls.append("terminate")

    say.player = _TermPlayer()
    monkeypatch.setattr(
        say, "stop_system_speech", lambda: (_ for _ in ()).throw(AssertionError("unsafe call in on_term"))
    )
    try:
        say.on_term()
        assert say.stopping.is_set() is True
        assert term_calls == ["terminate"]
    finally:
        say.player = None
        say.stopping.clear()

    # 2. Windows process-tree kill calls taskkill /PID <pid> /T /F
    monkeypatch.setattr(say.shutil, "which", lambda cmd: "C:\\Windows\\taskkill.exe" if cmd == "taskkill" else None)
    tk_calls: list[list[str]] = []

    def _fake_tk(cmd, **_kw):
        tk_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(say.subprocess, "run", _fake_tk)
    say._kill_pid_tree_windows(4321)
    assert tk_calls == [["taskkill", "/PID", "4321", "/T", "/F"]]

    # 3. _pid_alive() returns False on PermissionError and stop() drops stale PID file fast
    state_dir = tmp_path / "perm-state"
    state_dir.mkdir()
    monkeypatch.setattr(say, "STATE", str(state_dir))
    monkeypatch.setattr(say, "NOW", str(state_dir / "now.json"))
    monkeypatch.setattr(say, "stop_system_speech", lambda: None)
    monkeypatch.undo()  # reset only targeted patches via fresh module reload below if needed
    say = _load_mod("say")
    monkeypatch.setattr(say, "STATE", str(state_dir))
    monkeypatch.setattr(say, "NOW", str(state_dir / "now.json"))
    monkeypatch.setattr(say, "stop_system_speech", lambda: None)

    perm_pid_path = state_dir / "job-perm-job.pid"
    perm_pid_path.write_text("555555", encoding="utf-8")
    monkeypatch.setattr(say.os, "kill", lambda _pid, _sig: (_ for _ in ()).throw(PermissionError("denied")))
    assert say._pid_alive(555555) is False
    t0 = time.monotonic()
    say.stop("perm-job")
    assert time.monotonic() - t0 < 0.5
    assert not perm_pid_path.exists()

    # Path-traversal / slash job_id is hashed deterministically inside STATE
    bad_path = Path(say.pid_file("bad/id"))
    assert bad_path.parent == state_dir and bad_path.name.startswith("job-h-")
    trav_path = Path(say.pid_file("../etc/passwd"))
    assert trav_path.parent == state_dir and trav_path.name.startswith("job-h-")

    if sys.platform == "win32":
        return

    # 4. Unreaped POSIX zombie PID returns False immediately without 2s spin
    say = _load_mod("say")
    monkeypatch.setattr(say, "STATE", str(state_dir))
    monkeypatch.setattr(say, "NOW", str(state_dir / "now.json"))
    monkeypatch.setattr(say, "stop_system_speech", lambda: None)
    zombie = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if say._is_zombie_pid(zombie.pid):
                break
            time.sleep(0.02)
        assert say._pid_alive(zombie.pid) is False
        z_path = state_dir / "job-zombie.pid"
        z_path.write_text(str(zombie.pid), encoding="utf-8")
        t1 = time.monotonic()
        say.stop("zombie")
        assert time.monotonic() - t1 < 0.5
        assert not z_path.exists()
    finally:
        zombie.wait(timeout=2.0)

    # 5. Live CLI checks: --stop preview does not brick --preview; bad/id succeeds; --stop "" is a no-op
    vh = tmp_path / "vh"
    log_path = tmp_path / "cli.jsonl"
    env = _make_stub_system_player(tmp_path / "stubs", log_path, 0.08)
    env["HERDR_VOICE_HOME"] = str(vh)
    say_script = str(BIN_DIR / "say.py")

    assert (
        subprocess.run(
            [sys.executable, say_script, "--preview", "system:Samantha", "prev-before"],
            env=env,
            check=False,
            timeout=10.0,
        ).returncode
        == 0
    )
    assert (
        subprocess.run([sys.executable, say_script, "--stop", "preview"], env=env, check=False, timeout=10.0).returncode
        == 0
    )
    assert (
        subprocess.run(
            [sys.executable, say_script, "--preview", "system:Samantha", "prev-after"],
            env=env,
            check=False,
            timeout=10.0,
        ).returncode
        == 0
    )
    now_prev = json.loads((vh / "state" / "now.json").read_text(encoding="utf-8"))
    assert str(now_prev["job"]).startswith("preview-") and now_prev["job"] != "preview"

    bad_job = json.dumps({"job": "bad/id", "sentences": ["bad-id"], "voice": "system:Samantha", "speed": 1.0})
    assert (
        subprocess.run([sys.executable, say_script, "--job", bad_job], env=env, check=False, timeout=10.0).returncode
        == 0
    )

    played = [json.loads(ln)["id"] for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert played == ["prev-before", "prev-after", "bad-id"]

    # --stop "" must NOT kill an active job
    long_env = {**env, "STUB_AUDIO_SLEEP": "5.0"}
    p_live = subprocess.Popen(
        [
            sys.executable,
            say_script,
            "--job",
            json.dumps({"job": "keep-alive", "sentences": ["keep-alive"], "voice": "system:Samantha", "speed": 1.0}),
        ],
        env=long_env,
    )
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not (vh / "state" / "job-keep-alive.pid").is_file():
            time.sleep(0.02)
        assert (
            subprocess.run(
                [sys.executable, say_script, "--stop", ""], env=long_env, check=False, timeout=10.0
            ).returncode
            == 0
        )
        time.sleep(0.2)
        assert p_live.poll() is None, "--stop '' must be a no-op and must not kill active jobs"
    finally:
        subprocess.run([sys.executable, say_script, "--stop", "keep-alive"], env=long_env, check=False, timeout=10.0)
        p_live.wait(timeout=2.0)
