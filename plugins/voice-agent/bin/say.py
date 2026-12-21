#!/usr/bin/env python3
"""Reads sentences aloud for the Herdr voice-agent mod, one job at a time.

say.py --job JSON      speak a job: {"job", "terminal", "sentences": [...], "voice", "model", "speed"}
say.py --stop [JOB]    stop that job (default: the one being spoken)
say.py --preview VOICE [TEXT] [--model MODEL]
say.py --check         verify API / playback readiness (prints JSON)
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common

DATA = bifrost_common.data_dir()
STATE = os.path.join(DATA, "state")
VOICES = os.path.join(DATA, "voices")
NOW = os.path.join(STATE, "now.json")

stopping = threading.Event()
player = None
_MAX_CANCELED_JOBS = 64


def lock_file() -> str:
    return os.path.join(STATE, "say.lock")


def meta_lock_file() -> str:
    return os.path.join(STATE, "say-meta.lock")


def canceled_file() -> str:
    return os.path.join(STATE, "say-canceled.json")


def _try_lock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


def _is_lock_contention(exc: OSError) -> bool:
    return isinstance(exc, BlockingIOError) or exc.errno in (
        errno.EACCES,
        errno.EAGAIN,
        errno.EDEADLK,
        getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
    )


@contextlib.contextmanager
def _meta_lock():
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(meta_lock_file(), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        while True:
            try:
                _try_lock_fd(fd)
                break
            except OSError as exc:
                if not _is_lock_contention(exc):
                    raise
                time.sleep(0.01)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                _unlock_fd(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def _playback_lock():
    os.makedirs(STATE, exist_ok=True)
    fd = os.open(lock_file(), os.O_CREAT | os.O_RDWR, 0o600)
    acquired = False
    try:
        while not stopping.is_set():
            try:
                _try_lock_fd(fd)
                acquired = True
                break
            except OSError as exc:
                if not _is_lock_contention(exc):
                    raise
                stopping.wait(0.05)
        yield acquired
    finally:
        if acquired:
            with contextlib.suppress(OSError):
                _unlock_fd(fd)
        os.close(fd)


def _read_canceled_jobs_unlocked() -> list[str]:
    data = bifrost_common.read_json(canceled_file())
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if isinstance(x, str) and x]


def _mark_job_canceled(job_id: str) -> None:
    if not job_id:
        return
    with _meta_lock():
        path = canceled_file()
        items = [j for j in _read_canceled_jobs_unlocked() if j != job_id]
        items.append(job_id)
        bifrost_common.write_json_atomic(path, items[-_MAX_CANCELED_JOBS:])
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.chmod(path, 0o600)


def is_job_canceled(job_id: str) -> bool:
    if not job_id:
        return False
    with _meta_lock():
        return job_id in _read_canceled_jobs_unlocked()


def _terminate_player(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=0.5)
        return
    except (subprocess.TimeoutExpired, OSError):
        pass
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=0.5)


def write_now(status: dict) -> None:
    bifrost_common.write_json_atomic(NOW, status)


def _popen_kwargs() -> dict:
    return bifrost_common.popen_hidden()


def play_command(path: str, speed: float = 1.0) -> list[str]:
    rate = max(0.5, min(2.0, float(speed or 1.0)))
    if sys.platform == "win32":
        ext = os.path.splitext(path)[1].lower()
        if shutil.which("ffplay") and (abs(rate - 1.0) >= 0.01 or ext != ".wav"):
            cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"]
            if abs(rate - 1.0) >= 0.01:
                cmd += ["-af", f"atempo={rate:.2f}"]
            cmd.append(path)
            return cmd
        if ext == ".wav":
            return [
                sys.executable,
                "-c",
                "import sys, winsound; winsound.PlaySound(sys.argv[1], winsound.SND_FILENAME)",
                path,
            ]
        raise RuntimeError("ffplay is required on Windows to play non-WAV audio")
    if sys.platform == "darwin" and shutil.which("afplay"):
        cmd = ["afplay"]
        if abs(rate - 1.0) >= 0.01:
            cmd += ["-r", f"{rate:.2f}", "-q", "1"]
        cmd.append(path)
        return cmd
    for cmd in (["pw-play", path], ["paplay", path], ["aplay", "-q", path]):
        if shutil.which(cmd[0]):
            return cmd
    raise RuntimeError("no audio player found (afplay, pw-play, paplay, or aplay)")


def stop_system_speech() -> None:
    if sys.platform == "win32":
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
    elif shutil.which("spd-say"):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(["spd-say", "-C"], check=False, stderr=subprocess.DEVNULL, timeout=1.0)


def on_term(*_) -> None:
    stopping.set()
    proc = player
    if proc is not None and proc.poll() is None:
        with contextlib.suppress(OSError):
            proc.terminate()
    stop_system_speech()


def _windows_speech_command(voice: str, speed: float) -> tuple[list[str], dict[str, str]]:
    rate = max(-10, min(10, round((speed - 1.0) * 5)))
    ps_bin = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = [int]$env:HERDR_VOICE_RATE; "
        "if ($env:HERDR_VOICE_NAME) { "
        "$m = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Name -like ('*' + $env:HERDR_VOICE_NAME + '*') } | Select-Object -First 1; "
        "if ($m) { $s.SelectVoice($m.VoiceInfo.Name) } }; "
        "$s.Speak($env:HERDR_VOICE_TEXT)"
    )
    env = dict(os.environ, HERDR_VOICE_RATE=str(rate), HERDR_VOICE_NAME=voice)
    return [ps_bin, "-NoProfile", "-NonInteractive", "-Command", script], env


def speak_system(job: dict, report) -> None:
    voice = job["voice"].split(":", 1)[1] if ":" in job["voice"] else ""
    speed = max(0.5, min(2.0, float(job.get("speed", 1.0))))
    global player
    try:
        for i, sentence in enumerate(job["sentences"]):
            if stopping.is_set():
                return
            report(i)
            env = None
            if sys.platform == "win32":
                cmd, env = _windows_speech_command(voice, speed)
                env["HERDR_VOICE_TEXT"] = sentence
            elif sys.platform == "darwin" and shutil.which("say"):
                wpm = str(round(180 * speed))
                cmd = ["say", "-r", wpm]
                if voice and not voice.startswith(("male", "female")):
                    cmd += ["-v", voice]
                cmd += ["--", sentence]
            else:
                v = voice or "male1"
                rate = str(max(-100, min(100, round((speed - 1.0) * 100))))
                cmd = ["spd-say", "-w", "-t", v, "-r", rate, "--", sentence]
            if stopping.is_set():
                return
            player = subprocess.Popen(cmd, env=env, **_popen_kwargs())
            if stopping.is_set():
                return
            player.wait()
    finally:
        proc = player
        player = None
        _terminate_player(proc)


def piper_model(name: str) -> str:
    if not name or os.path.basename(name) != name or name.startswith("."):
        raise ValueError(f"not a voice pack name: {name!r}")
    path = os.path.join(VOICES, f"{name}.onnx")
    if not (os.path.exists(path) and os.path.exists(path + ".json")):
        raise FileNotFoundError(f"voice pack {name} is not in {VOICES}")
    return path


def _play_queued_tts(sentences: list[str], synth_one, *, play_speed: float, report) -> None:
    tmp = tempfile.mkdtemp(prefix="herdr-voice-agent-")
    ready: queue.Queue[tuple[str, object]] = queue.Queue()
    abort = threading.Event()

    def synthesize() -> None:
        try:
            for i, sentence in enumerate(sentences):
                if stopping.is_set() or abort.is_set():
                    return
                ready.put(("ok", synth_one(i, sentence, tmp)))
        except BaseException as exc:
            ready.put(("err", exc))
        finally:
            ready.put(("done", None))

    threading.Thread(target=synthesize, daemon=True).start()
    global player
    try:
        for i in range(len(sentences)):
            while True:
                if stopping.is_set():
                    abort.set()
                    return
                try:
                    kind, payload = ready.get(timeout=0.1)
                    break
                except queue.Empty:
                    continue
            if kind == "err":
                abort.set()
                raise payload  # type: ignore[misc]
            if kind != "ok" or stopping.is_set():
                abort.set()
                return
            report(i)
            if stopping.is_set():
                abort.set()
                return
            player = subprocess.Popen(play_command(str(payload), play_speed), **_popen_kwargs())
            if stopping.is_set():
                abort.set()
                return
            player.wait()
    finally:
        abort.set()
        proc = player
        player = None
        _terminate_player(proc)
        shutil.rmtree(tmp, ignore_errors=True)


def speak_piper(job: dict, report) -> None:
    from piper import PiperVoice, SynthesisConfig

    voice = PiperVoice.load(piper_model(job["voice"].split(":", 1)[1]))
    speed = max(0.5, min(2.0, float(job.get("speed", 1.0))))
    config = SynthesisConfig(length_scale=1.0 / speed)

    def synth_one(i: int, sentence: str, tmp: str) -> str:
        path = os.path.join(tmp, f"{i}.wav")
        with wave.open(path, "wb") as w:
            voice.synthesize_wav(sentence, w, syn_config=config)
        return path

    _play_queued_tts(job["sentences"], synth_one, play_speed=1.0, report=report)


def parse_gemini_voice(voice_spec: str, job_model: str | None = None) -> tuple[str, str]:
    rest = voice_spec.split(":", 1)[1] if ":" in voice_spec else "Kore"
    if ":" in rest:
        model, voice_name = rest.split(":", 1)
    else:
        model = job_model or os.environ.get("HERDR_VOICE_TTS_MODEL") or bifrost_common.DEFAULT_TTS_MODEL
        voice_name = rest
    return model or bifrost_common.DEFAULT_TTS_MODEL, voice_name or "Kore"


def speak_gemini(job: dict, report) -> None:
    model, voice_name = parse_gemini_voice(job["voice"], job.get("model"))
    speed = max(0.5, min(2.0, float(job.get("speed", 1.0))))

    def synth_one(i: int, sentence: str, tmp: str) -> str:
        audio_bytes, ext = bifrost_common.gemini_tts(sentence, voice=voice_name, model=model)
        path = os.path.join(tmp, f"{i}.{ext}")
        with open(path, "wb") as f:
            f.write(audio_bytes)
        return path

    _play_queued_tts(job["sentences"], synth_one, play_speed=speed, report=report)


def pid_file(job_id: str) -> str:
    return os.path.join(STATE, f"job-{job_id}.pid")


def _unlink_own_pid_file(job_id: str) -> None:
    path = pid_file(job_id)
    own = str(os.getpid())
    try:
        with open(path, encoding="utf-8") as f:
            if f.read().strip() != own:
                return
        os.unlink(path)
    except OSError:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_pid_file(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
        val = int(raw)
        return val if val > 0 else None
    except (OSError, ValueError):
        return None


def _unlink_if_stale_pid_file(path: str, expected_pid: int | None) -> None:
    if expected_pid is None:
        with contextlib.suppress(OSError):
            os.unlink(path)
        return
    if _pid_alive(expected_pid):
        return
    current = _read_pid_file(path)
    if current is None or current == expected_pid:
        with contextlib.suppress(OSError):
            os.unlink(path)


def _write_pid_file_atomic(job_id: str) -> str:
    path = pid_file(job_id)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def speak(job: dict) -> None:
    job_id = str(job["job"])

    def report(i: int) -> None:
        write_now({"job": job_id, "index": i, "pid": os.getpid(), "done": False})

    os.makedirs(STATE, exist_ok=True)
    _write_pid_file_atomic(job_id)
    try:
        if stopping.is_set() or is_job_canceled(job_id):
            return
        with _playback_lock() as acquired:
            if not acquired or stopping.is_set() or is_job_canceled(job_id):
                return
            report(0)
            try:
                voice = job.get("voice") or "gemini:Kore"
                fallback_sys = (
                    "system:David"
                    if sys.platform == "win32"
                    else ("system:Samantha" if sys.platform == "darwin" else "system:male1")
                )
                if voice.startswith("gemini:"):
                    try:
                        speak_gemini(job, report)
                        return
                    except Exception as e:
                        if stopping.is_set() or is_job_canceled(job_id):
                            return
                        print(f"gemini TTS failed, falling back to system voice: {e}", file=sys.stderr)
                        job = dict(job, voice=fallback_sys)
                elif voice.startswith("piper:"):
                    try:
                        speak_piper(job, report)
                        return
                    except Exception as e:
                        if stopping.is_set() or is_job_canceled(job_id):
                            return
                        print(f"piper failed, using system voice: {e}", file=sys.stderr)
                        job = dict(job, voice=fallback_sys)
                speak_system(job, report)
            finally:
                write_now({"job": job_id, "index": -1, "pid": None, "done": True})
    finally:
        _unlink_own_pid_file(job_id)


def _wait_for_pids_exit(pids: set[int], timeout: float) -> set[int]:
    deadline = time.monotonic() + timeout
    alive = {pid for pid in pids if _pid_alive(pid)}
    while alive and time.monotonic() < deadline:
        time.sleep(0.05)
        alive = {pid for pid in alive if _pid_alive(pid)}
    return alive


def stop(job_id: str | None = None) -> None:
    self_pid = os.getpid()
    pids: set[int] = set()
    pid_paths: list[tuple[str, int | None]] = []

    if job_id:
        _mark_job_canceled(job_id)
        p_path = pid_file(job_id)
        if os.path.exists(p_path):
            pid = _read_pid_file(p_path)
            pid_paths.append((p_path, pid))
            if pid and pid != self_pid:
                pids.add(pid)
        now = bifrost_common.read_json(NOW)
        if isinstance(now, dict) and now.get("job") == job_id:
            now_pid = now.get("pid")
            if isinstance(now_pid, int) and now_pid > 0 and now_pid != self_pid:
                pids.add(now_pid)
    else:
        now = bifrost_common.read_json(NOW)
        if isinstance(now, dict):
            now_pid = now.get("pid")
            if isinstance(now_pid, int) and now_pid > 0 and now_pid != self_pid:
                pids.add(now_pid)
        try:
            names = os.listdir(STATE)
        except OSError:
            names = []
        for name in names:
            if name.startswith("job-") and name.endswith(".pid"):
                p_path = os.path.join(STATE, name)
                pid = _read_pid_file(p_path)
                pid_paths.append((p_path, pid))
                if pid and pid != self_pid:
                    pids.add(pid)

    signaled: set[int] = set()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            signaled.add(pid)
        except ProcessLookupError:
            pass
        except OSError:
            if _pid_alive(pid):
                signaled.add(pid)

    alive = _wait_for_pids_exit(signaled, 1.5)
    if alive:
        kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        for pid in alive:
            with contextlib.suppress(OSError):
                os.kill(pid, kill_sig)
        _wait_for_pids_exit(alive, 0.5)

    for p_path, pid in pid_paths:
        _unlink_if_stale_pid_file(p_path, pid)

    stop_system_speech()


def check_ready() -> None:
    has_api = bifrost_common.has_tts_api_credentials()
    has_player = bool(
        sys.platform == "win32"
        or (sys.platform == "darwin" and shutil.which("afplay"))
        or any(shutil.which(p) for p in ("pw-play", "paplay", "aplay"))
    )
    has_system = bool(
        sys.platform == "win32" or (sys.platform == "darwin" and shutil.which("say")) or shutil.which("spd-say")
    )
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    print(
        json.dumps(
            {
                "ok": (has_api and has_player) or has_system,
                "bifrost_key": has_api,
                "player": has_player,
                "system_voice": has_system,
                "ffmpeg": has_ffmpeg,
            }
        )
    )


def main() -> None:
    if sys.platform != "win32":
        os.umask(0o077)
    signal.signal(signal.SIGTERM, on_term)
    args = sys.argv[1:]
    if args[:1] == ["--check"]:
        check_ready()
    elif args[:1] == ["--stop"]:
        stop(args[1] if len(args) > 1 else None)
    elif args[:1] == ["--preview"] and len(args) >= 2:
        voice = args[1]
        rest = args[2:]
        model = os.environ.get("TTS_MODEL") or None
        speed = float(os.environ.get("SPEED", "1"))
        if "--model" in rest:
            idx = rest.index("--model")
            if idx + 1 < len(rest):
                model = rest[idx + 1]
                rest = rest[:idx] + rest[idx + 2 :]
        if "--speed" in rest:
            idx = rest.index("--speed")
            if idx + 1 < len(rest):
                speed = float(rest[idx + 1])
                rest = rest[:idx] + rest[idx + 2 :]
        label = voice.split(":")[-1].replace("_", " ")
        text = rest[0] if rest else f"Hello, I am {label}. This is how I sound when I read a reply to you."
        stop()
        speak(
            {
                "job": "preview",
                "sentences": [text],
                "voice": voice,
                "model": model,
                "speed": speed,
            }
        )
    elif args[:1] == ["--job"] and len(args) == 2:
        speak(json.loads(args[1]))
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
