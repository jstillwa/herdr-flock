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
import hashlib
import json
import os
import queue
import re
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
_active_job: str | None = None
_active_index = 0
_MAX_CANCELED_JOBS = 64
_SAFE_JOB_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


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


def _kill_pid_tree_windows(pid: int) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    if shutil.which("taskkill"):
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=2.0,
                **_popen_kwargs(),
            )
            if res.returncode == 0 or not _pid_alive(pid):
                return
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGTERM)


def _terminate_player(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    pid = getattr(proc, "pid", None)
    if sys.platform == "win32" and isinstance(pid, int) and pid > 0:
        _kill_pid_tree_windows(pid)
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=0.5)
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


def _wait_player(proc) -> None:
    while not stopping.is_set():
        try:
            proc.wait(timeout=0.05)
            return
        except subprocess.TimeoutExpired:
            continue


def _record_player(proc) -> None:
    job_id = _active_job
    pid = getattr(proc, "pid", None)
    if not job_id or not isinstance(pid, int) or pid <= 0:
        return
    with contextlib.suppress(OSError):
        _write_pid_value_atomic(player_pid_file(job_id), pid)
    write_now({"job": job_id, "index": _active_index, "pid": os.getpid(), "player_pid": pid, "done": False})


def _clear_player(proc) -> None:
    if _active_job:
        pid = getattr(proc, "pid", None)
        _unlink_pid_file_if_matches(player_pid_file(_active_job), pid if isinstance(pid, int) else None)


def _finish_player() -> None:
    global player
    proc, player = player, None
    _terminate_player(proc)
    _clear_player(proc)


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
            proc = subprocess.Popen(cmd, env=env, **_popen_kwargs())
            player = proc
            _record_player(proc)
            if stopping.is_set():
                return
            _wait_player(proc)
            _finish_player()
    finally:
        _finish_player()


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
            proc = subprocess.Popen(play_command(str(payload), play_speed), **_popen_kwargs())
            player = proc
            _record_player(proc)
            if stopping.is_set():
                abort.set()
                return
            _wait_player(proc)
            _finish_player()
    finally:
        abort.set()
        _finish_player()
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


def _safe_job_key(job_id: str) -> str:
    if _SAFE_JOB_RE.fullmatch(job_id) and ".." not in job_id:
        return job_id
    return "h-" + hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:24]


def pid_file(job_id: str) -> str:
    return os.path.join(STATE, f"job-{_safe_job_key(job_id)}.pid")


def player_pid_file(job_id: str) -> str:
    return os.path.join(STATE, f"job-{_safe_job_key(job_id)}.player.pid")


def _unlink_pid_file_if_matches(path: str, expected_pid: int | None) -> None:
    try:
        if expected_pid is not None:
            with open(path, encoding="utf-8") as f:
                raw = f.read().strip()
            if raw and raw != str(expected_pid):
                return
        os.unlink(path)
    except OSError:
        pass


def _unlink_own_pid_file(job_id: str) -> None:
    _unlink_pid_file_if_matches(pid_file(job_id), os.getpid())


def _is_zombie_pid(pid: int) -> bool:
    stat_path = f"/proc/{pid}/stat"
    if os.path.exists(stat_path):
        with contextlib.suppress(OSError), open(stat_path, encoding="utf-8", errors="replace") as f:
            data = f.read()
            rp = data.rfind(")")
            rest = data[rp + 2 :].split() if rp != -1 else []
            return bool(rest) and rest[0] == "Z"
        return False
    ps_bin = shutil.which("ps") or ("/bin/ps" if os.path.exists("/bin/ps") else None)
    if not ps_bin:
        return False
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        res = subprocess.run(
            [ps_bin, "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=False, timeout=0.5
        )
        return res.returncode == 0 and res.stdout.strip().startswith("Z")
    return False


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return sys.platform == "win32" or not _is_zombie_pid(pid)


def _read_pid_file(path: str) -> int | None:
    try:
        with open(path, encoding="utf-8") as f:
            val = int(f.read().strip())
        return val if val > 0 else None
    except (OSError, ValueError):
        return None


def _unlink_if_stale_pid_file(path: str, expected_pid: int | None, force: bool = False) -> None:
    if expected_pid is None or (
        (force or not _pid_alive(expected_pid)) and _read_pid_file(path) in (None, expected_pid)
    ):
        with contextlib.suppress(OSError):
            os.unlink(path)


def _write_pid_value_atomic(path: str, pid: int) -> str:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(pid))
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def _write_pid_file_atomic(job_id: str) -> str:
    return _write_pid_value_atomic(pid_file(job_id), os.getpid())


def speak(job: dict) -> None:
    global _active_job, _active_index
    job_id = str(job["job"])

    def report(i: int) -> None:
        global _active_index
        _active_index = i
        write_now({"job": job_id, "index": i, "pid": os.getpid(), "player_pid": None, "done": False})

    os.makedirs(STATE, exist_ok=True)
    _write_pid_file_atomic(job_id)
    try:
        if stopping.is_set() or is_job_canceled(job_id):
            return
        with _playback_lock() as acquired:
            if not acquired or stopping.is_set() or is_job_canceled(job_id):
                return
            _active_job = job_id
            _active_index = 0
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
                if stopping.is_set():
                    stop_system_speech()
                _active_job = None
                _active_index = 0
                write_now({"job": job_id, "index": -1, "pid": None, "player_pid": None, "done": True})
    finally:
        _unlink_own_pid_file(job_id)


def _wait_for_pids_exit(pids: set[int], timeout: float) -> set[int]:
    deadline = time.monotonic() + timeout
    alive = {pid for pid in pids if _pid_alive(pid)}
    while alive and time.monotonic() < deadline:
        time.sleep(0.05)
        alive = {pid for pid in alive if _pid_alive(pid)}
    return alive


def _add_int_pid(target: set[int], val: object, self_pid: int) -> None:
    if isinstance(val, int) and not isinstance(val, bool) and val > 0 and val != self_pid:
        target.add(val)


def _scan_pids(
    job_id: str | None,
    key: str,
    suf: str,
    excl: str | None,
    pids: set[int],
    paths: dict[str, int | None],
    self_pid: int,
) -> None:
    now = bifrost_common.read_json(NOW)
    if isinstance(now, dict) and (job_id is None or now.get("job") == job_id):
        _add_int_pid(pids, now.get(key), self_pid)
    if job_id is not None:
        cand = [player_pid_file(job_id) if key == "player_pid" else pid_file(job_id)]
    else:
        try:
            cand = [
                os.path.join(STATE, n)
                for n in os.listdir(STATE)
                if n.startswith("job-") and n.endswith(suf) and (not excl or not n.endswith(excl))
            ]
        except OSError:
            cand = []
    for p_path in cand:
        if os.path.exists(p_path):
            pid = _read_pid_file(p_path)
            paths[p_path] = pid
            _add_int_pid(pids, pid, self_pid)


def _terminate_pids_posix(pids: set[int], wait_secs: float, self_pid: int) -> tuple[set[int], set[int]]:
    signaled, perm_denied = set(), set()
    for pid in pids:
        if pid == self_pid:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            signaled.add(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            perm_denied.add(pid)
        except OSError:
            if _pid_alive(pid):
                signaled.add(pid)
    _wait_for_pids_exit(signaled, wait_secs)
    return signaled, perm_denied


def _sigkill_alive(pids: set[int]) -> None:
    alive = {pid for pid in pids if _pid_alive(pid)}
    if alive:
        kill_sig = getattr(signal, "SIGKILL", signal.SIGTERM)
        for pid in alive:
            with contextlib.suppress(OSError):
                os.kill(pid, kill_sig)
        _wait_for_pids_exit(alive, 0.5)


def _terminate_player_pids(player_pids: set[int], self_pid: int) -> set[int]:
    live = {pid for pid in player_pids if pid != self_pid and _pid_alive(pid)}
    if not live:
        return set()
    if sys.platform == "win32":
        for pid in live:
            _kill_pid_tree_windows(pid)
        _wait_for_pids_exit(live, 0.5)
        return set()
    signaled, perm_denied = _terminate_pids_posix(live, 0.5, self_pid)
    _sigkill_alive(signaled)
    return perm_denied


def _clear_now_if_stopped(job_id: str | None, target_pids: set[int], self_pid: int) -> None:
    with _meta_lock():
        now = bifrost_common.read_json(NOW)
        if not isinstance(now, dict) or now.get("done", True):
            return
        now_job, now_pid = now.get("job"), now.get("pid")
        if (job_id is not None and now_job != job_id) or now_pid == self_pid:
            return
        if now_pid in target_pids or not _pid_alive(now_pid):
            write_now({"job": now_job, "index": -1, "pid": None, "player_pid": None, "done": True})


def stop(job_id: str | None = None) -> None:
    if job_id is not None:
        if not job_id:
            return
        _mark_job_canceled(job_id)
    self_pid = os.getpid()
    say_pids, player_pids = set(), set()
    say_paths, player_paths = {}, {}
    _scan_pids(job_id, "pid", ".pid", ".player.pid", say_pids, say_paths, self_pid)
    _scan_pids(job_id, "player_pid", ".player.pid", None, player_pids, player_paths, self_pid)
    perm_denied: set[int] = set()
    if sys.platform == "win32":
        for pid in say_pids:
            _kill_pid_tree_windows(pid)
        target_pids = set(say_pids)
        _wait_for_pids_exit(say_pids, 0.5)
    else:
        signaled, perm_denied = _terminate_pids_posix(say_pids, 1.5, self_pid)
        target_pids = set(signaled)
        _scan_pids(job_id, "player_pid", ".player.pid", None, player_pids, player_paths, self_pid)
        _sigkill_alive(signaled)
    _scan_pids(job_id, "player_pid", ".player.pid", None, player_pids, player_paths, self_pid)
    perm_denied |= _terminate_player_pids(player_pids, self_pid)
    for p_path, pid in {**say_paths, **player_paths}.items():
        _unlink_if_stale_pid_file(p_path, pid, force=pid in perm_denied)
    _clear_now_if_stopped(job_id, target_pids, self_pid)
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
                "job": f"preview-{time.time_ns()}-{os.getpid()}",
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
