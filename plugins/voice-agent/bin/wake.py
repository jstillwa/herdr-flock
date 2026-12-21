#!/usr/bin/env python3
"""On-device wake-word listener for the Herdr voice-agent mod (sherpa-onnx KWS).

wake.py --check
wake.py --setup
wake.py --start [--phrase "hey herdr"] [--threshold 0.25] [--barge-in]
wake.py --stop
wake.py --daemon [--phrase "hey herdr"] [--threshold 0.25] [--barge-in]
wake.py --test-wav FILE [--phrase "hey herdr"] [--threshold 0.25] [--no-transcribe]
"""

from __future__ import annotations

import collections
import json
import math
import os
import signal
import struct
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common
import listen
import say as say_mod
import wake_setup

DATA = wake_setup.DATA
STATE = wake_setup.STATE
WAKE_JSON = os.path.join(STATE, "wake.json")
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

stopping = threading.Event()
_mic_proc: subprocess.Popen | None = None


def write_wake_state(payload: dict) -> None:
    bifrost_common.write_json_atomic(WAKE_JSON, payload)


def pcm_rms(chunk: bytes) -> float:
    n = len(chunk) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", chunk[: n * 2])
    return math.sqrt(sum(s * s for s in samples) / n)


def pcm_rms_and_floats(chunk: bytes) -> tuple[float, list[float]]:
    n = len(chunk) // 2
    if n <= 0:
        return 0.0, []
    samples = struct.unpack(f"<{n}h", chunk[: n * 2])
    total = 0
    floats = [0.0] * n
    inv = 1.0 / 32768.0
    for i, s in enumerate(samples):
        total += s * s
        floats[i] = s * inv
    return math.sqrt(total / n), floats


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


def build_spotter(phrases: list[str], threshold: float):
    import sherpa_onnx

    mdir = wake_setup.model_dir()
    files = wake_setup.model_files(mdir)
    if not files:
        raise RuntimeError(f"KWS model missing in {mdir}; run wake.py --setup")
    expanded = wake_setup.write_keywords_file(phrases, mdir, WAKE_KEYWORDS)
    kws = sherpa_onnx.KeywordSpotter(
        tokens=files["tokens"],
        encoder=files["encoder"],
        decoder=files["decoder"],
        joiner=files["joiner"],
        keywords_file=WAKE_KEYWORDS,
        num_threads=1,
        sample_rate=SAMPLE_RATE,
        keywords_score=1.0,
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
    speech_thresh = max(320.0, noise_rms * 2.3)
    cont_thresh = max(240.0, noise_rms * 1.8)
    heard_speech = False
    voiced_streak = 0
    silent_chunks = 0

    for idx in range(MAX_CAPTURE_CHUNKS):
        if stopping.is_set():
            return b""
        chunk = read_chunk()
        if not chunk:
            break
        frames.append(chunk)
        rms = pcm_rms(chunk)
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
            except Exception:
                pass


def on_term(*_) -> None:
    stopping.set()
    _terminate_mic()


def _spawn_mic() -> tuple[subprocess.Popen, str | None]:
    global _mic_proc
    cmd, mic_label = listen.pcm_stream_command()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        **bifrost_common.popen_hidden(),
    )
    _mic_proc = proc
    return proc, mic_label


def _handle_wake_hit(
    proc: subprocess.Popen,
    keyword: str,
    preroll: list[bytes],
    noise_rms: float,
    expanded: list[str],
    emit,
) -> None:
    assert proc.stdout is not None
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
    if not captured_pcm:
        emit(
            "listening",
            {"event_id": f"{time.time_ns()}", "kind": "empty", "keyword": keyword, "text": ""},
            force=True,
        )
        return
    emit("transcribing", {"keyword": keyword}, force=True)
    wav_bytes = bifrost_common.pcm_to_wav(captured_pcm, sample_rate=SAMPLE_RATE)
    try:
        raw_text = listen.transcribe_wav_bytes(wav_bytes)
    except Exception as e:
        emit(
            "listening",
            {"event_id": f"{time.time_ns()}", "kind": "error", "keyword": keyword, "error": str(e)},
            force=True,
        )
        return
    cleaned = wake_setup.strip_wake_prefix(raw_text, expanded)
    emit(
        "listening",
        {
            "event_id": f"{time.time_ns()}",
            "kind": "transcript" if cleaned else "empty",
            "keyword": keyword,
            "text": cleaned,
            "raw_text": raw_text,
        },
        force=True,
    )


def run_daemon(raw_phrase: str, threshold: float, barge_in: bool) -> None:
    os.makedirs(STATE, exist_ok=True)
    with open(WAKE_PID, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))

    phrases = wake_setup.expand_wake_phrases(raw_phrase)
    kws, expanded = build_spotter(phrases, threshold)
    stream = kws.create_stream()
    display_phrase = (raw_phrase or wake_setup.DEFAULT_WAKE_PHRASE).strip()
    base_info = {"phrase": display_phrase, "phrases": expanded, "barge_in": barge_in, "pid": os.getpid()}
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

    noise_rms = 180.0
    preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
    tts_cooldown_until = 0.0
    last_hb_check = time.monotonic()

    try:
        while not stopping.is_set():
            if is_manual_recording():
                _terminate_mic()
                emit("paused", {"reason": "manual_talk"})
                time.sleep(0.25)
                continue

            try:
                proc, mic_label = _spawn_mic()
            except Exception as e:
                emit("error", {"error": str(e)}, force=True)
                time.sleep(2.0)
                continue

            base_info["mic"] = mic_label
            emit("listening", force=True)
            assert proc.stdout is not None

            while not stopping.is_set():
                now_mono = time.monotonic()
                if now_mono - last_hb_check >= 15.0:
                    last_hb_check = now_mono
                    if heartbeat_stale():
                        stopping.set()
                        break

                if is_manual_recording():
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

                if last_state != "listening":
                    emit("listening")

                rms, floats = pcm_rms_and_floats(chunk)
                noise_rms = max(80.0, min(1200.0, 0.92 * noise_rms + 0.08 * rms))
                preroll.append(chunk)

                keyword = _feed_spotter(kws, stream, floats)
                if not keyword:
                    continue

                _handle_wake_hit(proc, keyword, list(preroll), noise_rms, expanded, emit)
                preroll.clear()
                kws.reset_stream(stream)
                if stopping.is_set():
                    break

            _terminate_mic()
            if not stopping.is_set():
                time.sleep(1.0)
    finally:
        _terminate_mic()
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
    kw: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kw["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
            | getattr(subprocess, "DETACHED_PROCESS", 0x8)
        )
    else:
        kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kw)
    return {"ok": True, "pid": proc.pid, "phrase": raw_phrase or wake_setup.DEFAULT_WAKE_PHRASE}


def test_wav(wav_path: str, raw_phrase: str, threshold: float, do_transcribe: bool) -> dict:
    """Offline test helper: run KWS + VAD capture (+ optional STT) against a 16 kHz mono WAV."""
    phrases = wake_setup.expand_wake_phrases(raw_phrase)
    kws, expanded = build_spotter(phrases, threshold)
    stream = kws.create_stream()

    with wave.open(wav_path, "rb") as w:
        if w.getframerate() != SAMPLE_RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError("test-wav expects 16 kHz mono 16-bit PCM WAV")
        raw_pcm = w.readframes(w.getnframes())

    chunks = [raw_pcm[i : i + CHUNK_BYTES] for i in range(0, len(raw_pcm), CHUNK_BYTES)]
    chunks = [c for c in chunks if len(c) == CHUNK_BYTES]
    # Append 2s of trailing silence so endpointing terminates cleanly at end of test clips
    chunks.extend([b"\x00" * CHUNK_BYTES] * 20)

    preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
    noise_rms = 120.0
    idx = 0
    keyword = ""
    while idx < len(chunks):
        chunk = chunks[idx]
        idx += 1
        preroll.append(chunk)
        _rms, floats = pcm_rms_and_floats(chunk)
        keyword = _feed_spotter(kws, stream, floats)
        if keyword:
            break

    if not keyword:
        return {"detected": False, "keyword": "", "captured_seconds": 0.0, "text": ""}

    def next_chunk() -> bytes:
        nonlocal idx
        if idx >= len(chunks):
            return b""
        c = chunks[idx]
        idx += 1
        return c

    captured = capture_until_silence(next_chunk, list(preroll), noise_rms, chime_grace_chunks=0)
    seconds = round(len(captured) / (SAMPLE_RATE * 2), 2)
    raw_text = ""
    cleaned = ""
    if captured and do_transcribe:
        wav_bytes = bifrost_common.pcm_to_wav(captured, sample_rate=SAMPLE_RATE)
        raw_text = listen.transcribe_wav_bytes(wav_bytes)
        cleaned = wake_setup.strip_wake_prefix(raw_text, expanded)
    return {
        "detected": True,
        "keyword": keyword,
        "captured_seconds": seconds,
        "raw_text": raw_text,
        "text": cleaned,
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
    threshold = float(_parse_flag(args, "--threshold", "0.25"))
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
