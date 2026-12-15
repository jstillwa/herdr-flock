#!/usr/bin/env python3
"""Reads sentences aloud for the Herdr voice-agent mod, one job at a time.

say.py --job JSON      speak a job: {"job", "terminal", "sentences": [...], "voice", "model", "speed"}
say.py --stop [JOB]    stop that job (default: the one being spoken)
say.py --preview VOICE [TEXT] [--model MODEL]
say.py --check         verify API / playback readiness (prints JSON)
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common

DATA = os.environ.get("HERDR_VOICE_HOME", os.path.expanduser("~/.local/share/herdr-voice-agent"))
STATE = os.path.join(DATA, "state")
VOICES = os.path.join(DATA, "voices")
NOW = os.path.join(STATE, "now.json")

stopping = threading.Event()
player = None


def write_now(status: dict) -> None:
    os.makedirs(STATE, exist_ok=True)
    tmp = NOW + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f)
    os.replace(tmp, NOW)


def _popen_kwargs() -> dict:
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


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
        subprocess.run(["spd-say", "-C"], check=False, stderr=subprocess.DEVNULL)


def on_term(*_) -> None:
    stopping.set()
    if player and player.poll() is None:
        player.terminate()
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
        player = subprocess.Popen(cmd, env=env, **_popen_kwargs())
        player.wait()


def piper_model(name: str) -> str:
    if not name or os.path.basename(name) != name or name.startswith("."):
        raise ValueError(f"not a voice pack name: {name!r}")
    path = os.path.join(VOICES, f"{name}.onnx")
    if not (os.path.exists(path) and os.path.exists(path + ".json")):
        raise FileNotFoundError(f"voice pack {name} is not in {VOICES}")
    return path


def speak_piper(job: dict, report) -> None:
    from piper import PiperVoice, SynthesisConfig

    voice = PiperVoice.load(piper_model(job["voice"].split(":", 1)[1]))
    speed = max(0.5, min(2.0, float(job.get("speed", 1.0))))
    config = SynthesisConfig(length_scale=1.0 / speed)
    tmp = tempfile.mkdtemp(prefix="herdr-voice-agent-")
    ready: queue.Queue[str | None] = queue.Queue()

    def synthesize() -> None:
        for i, sentence in enumerate(job["sentences"]):
            if stopping.is_set():
                break
            path = os.path.join(tmp, f"{i}.wav")
            with wave.open(path, "wb") as w:
                voice.synthesize_wav(sentence, w, syn_config=config)
            ready.put(path)
        ready.put(None)

    threading.Thread(target=synthesize, daemon=True).start()
    global player
    try:
        for i in range(len(job["sentences"])):
            path = ready.get()
            if path is None or stopping.is_set():
                return
            report(i)
            player = subprocess.Popen(play_command(path, 1.0), **_popen_kwargs())
            player.wait()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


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
    tmp = tempfile.mkdtemp(prefix="herdr-voice-agent-")
    ready: queue.Queue[tuple[str, object]] = queue.Queue()

    def synthesize() -> None:
        try:
            for i, sentence in enumerate(job["sentences"]):
                if stopping.is_set():
                    break
                audio_bytes, ext = bifrost_common.gemini_tts(sentence, voice=voice_name, model=model)
                path = os.path.join(tmp, f"{i}.{ext}")
                with open(path, "wb") as f:
                    f.write(audio_bytes)
                ready.put(("ok", path))
            ready.put(("done", None))
        except Exception as e:
            ready.put(("err", e))

    threading.Thread(target=synthesize, daemon=True).start()
    global player
    try:
        for i in range(len(job["sentences"])):
            kind, payload = ready.get()
            if kind == "err":
                raise payload  # type: ignore[misc]
            if kind != "ok" or stopping.is_set():
                return
            report(i)
            player = subprocess.Popen(play_command(str(payload), speed), **_popen_kwargs())
            player.wait()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def pid_file(job_id: str) -> str:
    return os.path.join(STATE, f"job-{job_id}.pid")


def speak(job: dict) -> None:
    def report(i: int) -> None:
        write_now({"job": job["job"], "index": i, "pid": os.getpid(), "done": False})

    os.makedirs(STATE, exist_ok=True)
    with open(pid_file(job["job"]), "w") as f:
        f.write(str(os.getpid()))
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
                print(f"gemini TTS failed, falling back to system voice: {e}", file=sys.stderr)
                job = dict(job, voice=fallback_sys)
        elif voice.startswith("piper:"):
            try:
                speak_piper(job, report)
                return
            except Exception as e:
                print(f"piper failed, using system voice: {e}", file=sys.stderr)
                job = dict(job, voice=fallback_sys)
        speak_system(job, report)
    finally:
        write_now({"job": job["job"], "index": -1, "pid": None, "done": True})
        try:
            os.unlink(pid_file(job["job"]))
        except OSError:
            pass


def stop(job_id: str | None = None) -> None:
    try:
        if job_id:
            with open(pid_file(job_id)) as f:
                pid = int(f.read())
        else:
            with open(NOW, encoding="utf-8") as f:
                pid = json.load(f).get("pid")
        if pid:
            os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass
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
