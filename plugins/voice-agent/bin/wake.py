#!/usr/bin/env python3
"""On-device wake-word listener for the Herdr voice-agent mod (sherpa-onnx KWS).

wake.py --check
wake.py --setup
wake.py --start [--phrase "hey herdr"] [--threshold 0.15] [--barge-in]
wake.py --stop
wake.py --daemon [--phrase "hey herdr"] [--threshold 0.15] [--barge-in]
wake.py --test-wav FILE [--phrase "hey herdr"] [--threshold 0.15] [--no-transcribe]
"""

from __future__ import annotations

import collections
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common
import listen
import say as say_mod
import voice_routing
import wake_setup

DATA = wake_setup.DATA
STATE = wake_setup.STATE
WAKE_JSON = os.path.join(STATE, "wake.json")
WAKE_LOG = os.path.join(STATE, "wake.log")
WAKE_STDERR_LOG = os.path.join(STATE, "wake-stderr.log")
WAKE_PID = wake_setup.WAKE_PID
WAKE_KEYWORDS = os.path.join(STATE, "wake-keywords.txt")
HEARTBEAT = os.path.join(DATA, "spool", ".heartbeat")

SAMPLE_RATE = 16000
CHUNK_MS = 100
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_MS // 1000
CHUNK_BYTES = CHUNK_SAMPLES * 2
PREROLL_CHUNKS = 4  # 400 ms pre-roll so single-breath prompts don't clip first word
SILENCE_CHUNKS = 15  # 1.5 s trailing silence ends capture
NO_SPEECH_CHUNKS = 45  # 4.5 s timeout if user says nothing after wake word
MAX_CAPTURE_CHUNKS = 300  # 30 s hard cap
HEARTBEAT_STALE_SEC = 120.0
HEALTH_LOG_INTERVAL_SEC = 60.0
MAX_LOG_LINES = 200
STDERR_TAIL_LINES = 20

DEFAULT_THRESHOLD = 0.15
DEFAULT_KEYWORDS_SCORE = 1.0
DEFAULT_MAX_ACTIVE_PATHS = 12

stopping = threading.Event()
_mic_proc: subprocess.Popen | None = None
_log_lock = threading.Lock()

StreamingAGC = wake_setup.StreamingAGC
pcm_rms = wake_setup.pcm_rms
pcm_rms_and_floats = wake_setup.pcm_rms_and_floats


def log_event(event: str, **fields: object) -> None:
    """Append a bounded JSONL diagnostic entry to state/wake.log (0600, max 200 lines)."""
    record: dict[str, object] = {"ts": round(time.time(), 3), "event": event}
    record.update(fields)
    line = json.dumps(record, ensure_ascii=True)
    with _log_lock:
        existing: list[str] = []
        if os.path.isfile(WAKE_LOG):
            try:
                with open(WAKE_LOG, encoding="utf-8", errors="replace") as f:
                    existing = [ln.rstrip("\r\n") for ln in f if ln.strip()]
            except OSError:
                existing = []
        existing.append(line)
        if len(existing) > MAX_LOG_LINES:
            existing = existing[-MAX_LOG_LINES:]
        try:
            wake_setup.write_secure_lines(WAKE_LOG, existing)
        except OSError:
            pass


def write_wake_state(payload: dict) -> None:
    bifrost_common.write_json_atomic(WAKE_JSON, payload)


def _feed_spotter(kws, stream, floats: list[float]) -> str:
    stream.accept_waveform(SAMPLE_RATE, floats)
    while kws.is_ready(stream):
        kws.decode_stream(stream)
        hit = kws.get_result(stream)
        if hit:
            kws.reset_stream(stream)
            return hit
    return ""


def read_exact(stream, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size and not stopping.is_set():
        part = stream.read(size - len(buf))
        if not part:
            return b""
        buf.extend(part)
    return bytes(buf) if len(buf) == size else b""


def is_tts_playing() -> bool:
    now = bifrost_common.read_json(say_mod.NOW)
    if not isinstance(now, dict) or now.get("done", True):
        return False
    return wake_setup.is_pid_running(now.get("pid"))


def is_manual_recording() -> bool:
    return wake_setup.pid_alive(listen.PID) is not None


def heartbeat_stale() -> bool:
    try:
        return (time.time() - os.path.getmtime(HEARTBEAT)) > HEARTBEAT_STALE_SEC
    except OSError:
        return False


def play_chime() -> None:
    try:
        chime = wake_setup.ensure_chime_wav()
        cmd = say_mod.play_command(chime, 1.0)
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **bifrost_common.popen_hidden(),
        )
    except Exception:
        pass


def build_spotter(
    phrases: list[str],
    threshold: float,
    *,
    keywords_path: str | None = None,
    keywords_score: float = DEFAULT_KEYWORDS_SCORE,
    max_active_paths: int = DEFAULT_MAX_ACTIVE_PATHS,
):
    import sherpa_onnx

    mdir = wake_setup.model_dir()
    files = wake_setup.model_files(mdir)
    if not files:
        raise RuntimeError(f"KWS model missing in {mdir}; run wake.py --setup")
    kw_path = keywords_path or WAKE_KEYWORDS
    expanded = wake_setup.write_keywords_file(phrases, mdir, kw_path)
    kws = sherpa_onnx.KeywordSpotter(
        tokens=files["tokens"],
        encoder=files["encoder"],
        decoder=files["decoder"],
        joiner=files["joiner"],
        keywords_file=kw_path,
        num_threads=1,
        sample_rate=SAMPLE_RATE,
        max_active_paths=max(4, int(max_active_paths)),
        keywords_score=float(keywords_score),
        keywords_threshold=max(0.05, min(0.95, float(threshold))),
        provider="cpu",
    )
    return kws, expanded


def capture_until_silence(
    read_chunk,
    preroll: list[bytes],
    noise_rms: float,
    chime_grace_chunks: int = 2,
) -> bytes:
    """Record 100 ms PCM frames until trailing silence, no-speech timeout, or hard cap."""
    frames = list(preroll)
    clamped_noise = max(40.0, min(900.0, float(noise_rms)))
    speech_thresh = max(165.0, clamped_noise * 1.9)
    cont_thresh = max(125.0, clamped_noise * 1.5)
    rms_window: collections.deque[float] = collections.deque(maxlen=25)
    heard_speech = False
    voiced_streak = 1 if (chime_grace_chunks == 0 and preroll and pcm_rms(preroll[-1]) >= speech_thresh) else 0
    silent_chunks = 0

    for idx in range(MAX_CAPTURE_CHUNKS):
        if stopping.is_set():
            return b""
        chunk = read_chunk()
        if not chunk:
            break
        frames.append(chunk)
        rms = pcm_rms(chunk)
        rms_window.append(rms)
        floor_est = wake_setup.estimate_stationary_floor(rms_window, clamped_noise)
        if floor_est is not None:
            clamped_noise = max(40.0, min(900.0, 0.7 * clamped_noise + 0.3 * floor_est))
            speech_thresh = max(165.0, clamped_noise * 1.9)
            cont_thresh = max(125.0, clamped_noise * 1.5)
        in_grace = idx < chime_grace_chunks
        if not heard_speech:
            if not in_grace and rms >= speech_thresh:
                voiced_streak += 1
                if voiced_streak >= 2:
                    heard_speech = True
                    silent_chunks = 0
            elif not in_grace:
                voiced_streak = 0
            if idx + 1 >= NO_SPEECH_CHUNKS:
                return b""
        else:
            if rms >= cont_thresh:
                silent_chunks = 0
            else:
                silent_chunks += 1
                if silent_chunks >= SILENCE_CHUNKS:
                    break
    return b"".join(frames) if heard_speech else b""


def _drain_stderr(stream, tail: collections.deque[str]) -> None:
    try:
        for raw_line in iter(stream.readline, b""):
            text = raw_line.decode("utf-8", errors="replace").strip()
            if text:
                tail.append(text[:300])
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _terminate_mic() -> None:
    global _mic_proc
    proc = _mic_proc
    _mic_proc = None
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass


def on_term(*_) -> None:
    stopping.set()
    _terminate_mic()


def _spawn_mic() -> tuple[subprocess.Popen, str | None, collections.deque[str], threading.Thread]:
    global _mic_proc
    cmd, mic_label = listen.pcm_stream_command()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        **bifrost_common.popen_hidden(),
    )
    _mic_proc = proc
    stderr_tail: collections.deque[str] = collections.deque(maxlen=STDERR_TAIL_LINES)
    assert proc.stderr is not None
    reader = threading.Thread(target=_drain_stderr, args=(proc.stderr, stderr_tail), daemon=True)
    reader.start()
    return proc, mic_label, stderr_tail, reader


def _event_kind_for_route(route: dict) -> str:
    status = route.get("route_status", "default")
    if status == "unmatched":
        return "unmatched"
    if route.get("text") or route.get("action") in ("select", "focus"):
        return "transcript"
    return "empty"


def _handle_wake_hit(
    proc: subprocess.Popen,
    keyword: str,
    preroll: list[bytes],
    noise_rms: float,
    hit_rms: float,
    hit_gain: float,
    expanded: list[str],
    emit,
) -> None:
    assert proc.stdout is not None
    log_event(
        "wake_hit",
        keyword=keyword,
        rms=round(hit_rms, 1),
        gain=round(hit_gain, 2),
        noise_rms=round(noise_rms, 1),
    )
    play_chime()
    hit_id = f"{time.time_ns()}"
    emit("capturing", {"event_id": hit_id, "kind": "wake", "keyword": keyword}, force=True)
    captured_pcm = capture_until_silence(
        lambda: read_exact(proc.stdout, CHUNK_BYTES),
        preroll,
        noise_rms,
        chime_grace_chunks=2,
    )
    if stopping.is_set():
        return
    captured_seconds = round(len(captured_pcm) / (SAMPLE_RATE * 2), 2)
    log_event("capture_done", keyword=keyword, captured_seconds=captured_seconds, empty=not bool(captured_pcm))
    if not captured_pcm:
        emit(
            "listening",
            {
                "event_id": f"{time.time_ns()}",
                "kind": "empty",
                "keyword": keyword,
                "text": "",
                "raw_text": "",
                "route_status": "default",
                "action": "send",
                "target_address": None,
                "target_code": None,
                "target_heard": None,
                "confidence": 1.0,
            },
            force=True,
        )
        return
    emit("transcribing", {"keyword": keyword}, force=True)
    wav_bytes = bifrost_common.pcm_to_wav(captured_pcm, sample_rate=SAMPLE_RATE)
    try:
        route = listen.transcribe_wav_bytes_routed(wav_bytes, wake_phrases=expanded)
    except Exception as e:
        log_event("error", where="transcribe", keyword=keyword, error=str(e)[:240])
        emit(
            "listening",
            {"event_id": f"{time.time_ns()}", "kind": "error", "keyword": keyword, "error": str(e)},
            force=True,
        )
        return
    if route.get("route_status") == "default" and route.get("text"):
        cleaned = wake_setup.strip_wake_prefix(route["text"], expanded)
        route = dict(route, text=cleaned)
    kind = _event_kind_for_route(route)
    log_event(
        "route_result",
        keyword=keyword,
        kind=kind,
        route_status=route.get("route_status"),
        action=route.get("action"),
        target_code=route.get("target_code"),
        target_heard=route.get("target_heard"),
        confidence=route.get("confidence"),
        has_text=bool(route.get("text")),
    )
    emit(
        "listening",
        {
            "event_id": f"{time.time_ns()}",
            "kind": kind,
            "keyword": keyword,
            "text": route.get("text", ""),
            "raw_text": route.get("raw_text", ""),
            "route_status": route.get("route_status", "default"),
            "action": route.get("action", "send"),
            "target_address": route.get("target_address"),
            "target_code": route.get("target_code"),
            "target_heard": route.get("target_heard"),
            "confidence": route.get("confidence", 1.0),
        },
        force=True,
    )


def _log_ffmpeg_exit(
    proc: subprocess.Popen,
    stderr_tail: collections.deque[str],
    reader: threading.Thread,
    mic_label: str | None,
) -> None:
    rc = proc.poll()
    if rc is None or stopping.is_set():
        return
    reader.join(timeout=0.5)
    log_event(
        "ffmpeg_exit",
        mic=mic_label,
        returncode=rc,
        stderr_tail=" | ".join(stderr_tail),
    )


def _daemon_loop(
    kws,
    stream,
    expanded: list[str],
    barge_in: bool,
    base_info: dict,
    emit,
    get_last_state,
) -> None:
    agc = StreamingAGC()
    preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
    tts_cooldown_until = 0.0
    last_hb_check = time.monotonic()
    last_health_log = last_hb_check

    while not stopping.is_set():
        if is_manual_recording():
            _terminate_mic()
            emit("paused", {"reason": "manual_talk"})
            time.sleep(0.25)
            continue

        try:
            proc, mic_label, stderr_tail, stderr_thread = _spawn_mic()
        except Exception as e:
            log_event("error", where="spawn_mic", error=str(e)[:240])
            emit("error", {"error": str(e)}, force=True)
            time.sleep(2.0)
            continue

        base_info["mic"] = mic_label
        log_event("mic_open", mic=mic_label)
        emit("listening", force=True)
        assert proc.stdout is not None
        paused_for_talk = False

        while not stopping.is_set():
            now_mono = time.monotonic()
            if now_mono - last_hb_check >= 15.0:
                last_hb_check = now_mono
                if heartbeat_stale():
                    log_event("daemon_stop", pid=os.getpid(), reason="heartbeat_stale")
                    stopping.set()
                    break

            if now_mono - last_health_log >= HEALTH_LOG_INTERVAL_SEC:
                last_health_log = now_mono
                log_event(
                    "health",
                    mic=mic_label,
                    noise_rms=round(agc.noise_rms, 1),
                    peak_rms=round(agc.reset_peak(), 1),
                    gain=round(agc.gain, 2),
                )

            if is_manual_recording():
                paused_for_talk = True
                _terminate_mic()
                preroll.clear()
                kws.reset_stream(stream)
                emit("paused", {"reason": "manual_talk"})
                break

            chunk = read_exact(proc.stdout, CHUNK_BYTES)
            if not chunk:
                break

            if not barge_in and is_tts_playing():
                tts_cooldown_until = now_mono + 0.6
                preroll.clear()
                kws.reset_stream(stream)
                emit("paused", {"reason": "tts"})
                continue

            if not barge_in and now_mono < tts_cooldown_until:
                continue

            if get_last_state() != "listening":
                emit("listening")

            floats, raw_rms, applied_gain = agc.process(chunk)
            preroll.append(chunk)

            keyword = _feed_spotter(kws, stream, floats)
            if not keyword:
                continue

            _handle_wake_hit(
                proc,
                keyword,
                list(preroll),
                agc.noise_rms,
                raw_rms,
                applied_gain,
                expanded,
                emit,
            )
            preroll.clear()
            kws.reset_stream(stream)
            if stopping.is_set():
                break

        if not paused_for_talk:
            _log_ffmpeg_exit(proc, stderr_tail, stderr_thread, mic_label)
        _terminate_mic()
        if not stopping.is_set():
            time.sleep(1.0)


def run_daemon(raw_phrase: str, threshold: float, barge_in: bool) -> None:
    if sys.platform != "win32":
        os.umask(0o077)
    os.makedirs(STATE, exist_ok=True)
    with open(WAKE_PID, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    phrases = wake_setup.expand_wake_phrases(raw_phrase)
    kws, expanded = build_spotter(phrases, threshold)
    stream = kws.create_stream()
    display_phrase = (raw_phrase or wake_setup.DEFAULT_WAKE_PHRASE).strip()
    base_info: dict = {
        "phrase": display_phrase,
        "phrases": expanded,
        "barge_in": barge_in,
        "pid": os.getpid(),
    }
    last_state = ""
    last_extra: dict | None = None

    def emit(state: str, extra: dict | None = None, force: bool = False) -> None:
        nonlocal last_state, last_extra
        if not force and state == last_state and extra == last_extra:
            return
        last_state = state
        last_extra = extra
        payload = dict(base_info, state=state, at=time.time())
        if extra:
            payload.update(extra)
        write_wake_state(payload)

    log_event(
        "daemon_start",
        pid=os.getpid(),
        phrase=display_phrase,
        phrases=expanded,
        threshold=float(threshold),
        keywords_score=DEFAULT_KEYWORDS_SCORE,
        max_active_paths=DEFAULT_MAX_ACTIVE_PATHS,
        barge_in=barge_in,
    )

    try:
        _daemon_loop(kws, stream, expanded, barge_in, base_info, emit, lambda: last_state)
    except Exception as e:
        tb_tail = traceback.format_exc().strip().splitlines()[-3:]
        log_event("exception", where="daemon", error=str(e)[:240], traceback_tail=" | ".join(tb_tail))
        raise
    finally:
        _terminate_mic()
        log_event("daemon_stop", pid=os.getpid(), reason="shutdown")
        write_wake_state(dict(base_info, state="stopped", pid=None, at=time.time()))
        try:
            if wake_setup.pid_alive(WAKE_PID) == os.getpid():
                os.unlink(WAKE_PID)
        except OSError:
            pass


def stop_daemon() -> bool:
    pid = wake_setup.pid_alive(WAKE_PID)
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(40):
            if wake_setup.pid_alive(WAKE_PID) != pid:
                break
            time.sleep(0.05)
    try:
        os.unlink(WAKE_PID)
    except OSError:
        pass
    write_wake_state({"state": "stopped", "pid": None, "at": time.time()})
    return bool(pid)


def _open_daemon_stderr_fd() -> int:
    os.makedirs(STATE, exist_ok=True)
    # Use a dedicated file truncated on each start; never os.replace() it while held open.
    fd = os.open(WAKE_STDERR_LOG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if sys.platform != "win32":
        try:
            os.chmod(WAKE_STDERR_LOG, 0o600)
        except OSError:
            pass
    return fd


def start_daemon(raw_phrase: str, threshold: float, barge_in: bool) -> dict:
    py = wake_setup.venv_python()
    if not (os.path.isfile(py) and wake_setup.model_files() and wake_setup.has_sherpa(py)):
        status = wake_setup.check_wake()
        return {"ok": False, "error": "Wake word engine not set up", "status": status}
    stop_daemon()
    cmd = [
        py,
        os.path.abspath(__file__),
        "--daemon",
        "--phrase",
        raw_phrase or wake_setup.DEFAULT_WAKE_PHRASE,
        "--threshold",
        str(threshold),
    ]
    if barge_in:
        cmd.append("--barge-in")
    stderr_fd = _open_daemon_stderr_fd()
    kw: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": stderr_fd,
    }
    if sys.platform == "win32":
        kw["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        )
    else:
        kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kw)
    finally:
        os.close(stderr_fd)
    return {"ok": True, "pid": proc.pid, "phrase": raw_phrase or wake_setup.DEFAULT_WAKE_PHRASE}


def test_wav(wav_path: str, raw_phrase: str, threshold: float, do_transcribe: bool) -> dict:
    """Offline test helper: run StreamingAGC + KWS + VAD capture against a 16 kHz mono WAV."""
    phrases = wake_setup.expand_wake_phrases(raw_phrase)
    with tempfile.TemporaryDirectory(prefix="herdr-kws-test-") as td:
        temp_kw = os.path.join(td, "wake-keywords.txt")
        kws, expanded = build_spotter(phrases, threshold, keywords_path=temp_kw)
    stream = kws.create_stream()

    with wave.open(wav_path, "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("test-wav expects 16 kHz mono 16-bit PCM WAV")
        raw_pcm = w.readframes(w.getnframes())

    chunks = [raw_pcm[i : i + CHUNK_BYTES] for i in range(0, len(raw_pcm), CHUNK_BYTES)]
    chunks = [c for c in chunks if len(c) == CHUNK_BYTES]
    chunks.extend([b"\x00" * CHUNK_BYTES] * 20)

    agc = StreamingAGC()
    preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
    idx = 0
    keyword = ""
    hit_rms = 0.0
    hit_gain = 1.0
    while idx < len(chunks):
        chunk = chunks[idx]
        idx += 1
        preroll.append(chunk)
        floats, raw_rms, applied_gain = agc.process(chunk)
        keyword = _feed_spotter(kws, stream, floats)
        if keyword:
            hit_rms = raw_rms
            hit_gain = applied_gain
            break

    if not keyword:
        return {
            "detected": False,
            "keyword": "",
            "captured_seconds": 0.0,
            "text": "",
            "noise_rms": round(agc.noise_rms, 1),
            "peak_rms": round(agc.peak_rms, 1),
            "gain": round(agc.gain, 2),
        }

    def next_chunk() -> bytes:
        nonlocal idx
        if idx >= len(chunks):
            return b""
        c = chunks[idx]
        idx += 1
        return c

    captured = capture_until_silence(next_chunk, list(preroll), agc.noise_rms, chime_grace_chunks=0)
    seconds = round(len(captured) / (SAMPLE_RATE * 2), 2)
    route = voice_routing.default_route_result("")
    if captured and do_transcribe:
        wav_bytes = bifrost_common.pcm_to_wav(captured, sample_rate=SAMPLE_RATE)
        route = listen.transcribe_wav_bytes_routed(wav_bytes, wake_phrases=expanded)
        if route.get("route_status") == "default" and route.get("text"):
            route = dict(route, text=wake_setup.strip_wake_prefix(route["text"], expanded))
    return {
        "detected": True,
        "keyword": keyword,
        "captured_seconds": seconds,
        "rms": round(hit_rms, 1),
        "gain": round(hit_gain, 2),
        "noise_rms": round(agc.noise_rms, 1),
        "peak_rms": round(agc.peak_rms, 1),
        **route,
    }


def _parse_flag(args: list[str], name: str, default: str) -> str:
    if name in args:
        i = args.index(name)
        if i + 1 < len(args):
            return args[i + 1]
    return default


def main() -> None:
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    args = sys.argv[1:]
    phrase = _parse_flag(args, "--phrase", wake_setup.DEFAULT_WAKE_PHRASE)
    threshold = float(_parse_flag(args, "--threshold", str(DEFAULT_THRESHOLD)))
    barge_in = "--barge-in" in args

    if args[:1] == ["--check"]:
        print(json.dumps(wake_setup.check_wake()))
    elif args[:1] == ["--setup"]:
        try:
            res = wake_setup.setup_wake()
            print(json.dumps(res))
            if not res.get("ok"):
                sys.exit(1)
        except Exception as e:
            print(json.dumps({"ok": False, "error": str(e)}))
            sys.exit(1)
    elif args[:1] == ["--stop"]:
        stop_daemon()
        print(json.dumps({"ok": True, "stopped": True}))
    elif args[:1] == ["--start"]:
        res = start_daemon(phrase, threshold, barge_in)
        print(json.dumps(res))
        if not res.get("ok"):
            sys.exit(1)
    elif args[:1] == ["--daemon"]:
        run_daemon(phrase, threshold, barge_in)
    elif args[:1] == ["--test-wav"] and len(args) >= 2:
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            vpy = wake_setup.venv_python()
            if os.path.isfile(vpy) and os.path.abspath(vpy) != os.path.abspath(sys.executable):
                r = subprocess.run([vpy, os.path.abspath(__file__), *args], check=False)
                sys.exit(r.returncode)
        res = test_wav(args[1], phrase, threshold, do_transcribe="--no-transcribe" not in args)
        print(json.dumps(res))
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
