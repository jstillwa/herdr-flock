#!/usr/bin/env python3
"""Microphone input for the Herdr voice-agent mod.

listen.py start     start recording (prints {"mic": <source>})
listen.py stop      stop recording and transcribe via Bifrost/Gemini (prints {"text": ...})
listen.py cancel    stop recording and throw it away
listen.py warmup    check mic and API readiness
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common

DATA = bifrost_common.data_dir()
STATE = os.path.join(DATA, "state")
MODELS = os.path.join(DATA, "models")
WAV = os.path.join(STATE, "recording.wav")
PID = os.path.join(STATE, "recording.pid")

VIRTUAL_AUDIO_RE = re.compile(
    r"(teams|blackhole|loopback|soundflower|virtual|aggregate|zoom|obs|monitor)", re.IGNORECASE
)


class NoMicrophone(Exception):
    pass


def macos_audio_devices() -> list[tuple[str, str]]:
    if not shutil.which("ffmpeg"):
        raise NoMicrophone("ffmpeg is required on macOS for microphone recording (brew install ffmpeg)")
    proc = subprocess.run(
        ["ffmpeg", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
        check=False,
        capture_output=True,
        text=True,
    )
    devices = []
    in_audio = False
    for line in proc.stderr.splitlines():
        if "AVFoundation audio devices:" in line:
            in_audio = True
            continue
        if "AVFoundation video devices:" in line:
            in_audio = False
            continue
        if in_audio:
            m = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
            if m:
                devices.append((m.group(1), m.group(2)))
    return devices


def macos_default_input_name() -> str | None:
    try:
        out = subprocess.check_output(["system_profiler", "SPAudioDataType", "-json"], text=True, timeout=5)
        data = json.loads(out)
        for item in data.get("SPAudioDataType", []):
            for dev in item.get("_items", []):
                if dev.get("coreaudio_default_audio_input_device") == "spaudio_yes":
                    return dev.get("_name")
    except Exception:
        pass
    return None


def macos_microphone() -> tuple[str, str]:
    devices = macos_audio_devices()
    if not devices:
        raise NoMicrophone("No macOS microphone input device found")

    override = os.environ.get("HERDR_VOICE_MIC", "").strip()
    if override:
        idx = override.lstrip(":")
        for dev_idx, dev_name in devices:
            if idx == dev_idx or override.lower() in dev_name.lower():
                return dev_idx, dev_name
        return idx, override

    default_name = macos_default_input_name()
    if default_name:
        for dev_idx, dev_name in devices:
            if dev_name == default_name and not VIRTUAL_AUDIO_RE.search(dev_name):
                return dev_idx, dev_name

    for dev_idx, dev_name in devices:
        if not VIRTUAL_AUDIO_RE.search(dev_name):
            return dev_idx, dev_name

    return devices[0]


def linux_microphone() -> str | None:
    if os.environ.get("HERDR_VOICE_MIC"):
        return os.environ["HERDR_VOICE_MIC"]
    try:
        out = subprocess.run(
            ["pactl", "-f", "json", "list", "sources"], check=False, capture_output=True, text=True
        ).stdout
        sources = json.loads(out)
    except (FileNotFoundError, ValueError):
        return None
    plugged, unknown = [], []
    for s in sources:
        if s.get("monitor_source") or s["name"].endswith(".monitor"):
            continue
        port = next((p for p in s.get("ports", []) if p.get("name") == s.get("active_port")), None)
        availability = (port or {}).get("availability", "unknown")
        if availability == "available":
            plugged.append(s["name"])
        elif availability != "not available":
            unknown.append(s["name"])
    if plugged or unknown:
        return (plugged + unknown)[0]
    raise NoMicrophone("No microphone is connected")


def windows_audio_devices() -> list[str]:
    if not shutil.which("ffmpeg"):
        raise NoMicrophone("ffmpeg is required on Windows for microphone recording (winget install Gyan.FFmpeg)")
    proc = subprocess.run(
        ["ffmpeg", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
        check=False,
        capture_output=True,
        text=True,
        **bifrost_common.popen_hidden(),
    )
    devices: list[str] = []
    for line in proc.stderr.splitlines():
        if "(audio)" not in line:
            continue
        m = re.search(r'"([^"]+)"\s*\(audio\)', line)
        if m:
            devices.append(m.group(1))
    return devices


def windows_microphone() -> str:
    override = os.environ.get("HERDR_VOICE_MIC", "").strip()
    if override:
        return override
    devices = windows_audio_devices()
    if not devices:
        raise NoMicrophone("No Windows microphone input device found")
    for dev in devices:
        if not VIRTUAL_AUDIO_RE.search(dev):
            return dev
    return devices[0]


def _capture_command(stream: bool) -> tuple[list[str], str | None]:
    """Build cross-platform 16 kHz mono capture command (stdout PCM stream or WAV file)."""
    if sys.platform == "win32":
        dev_name = windows_microphone()
        prefix = ["ffmpeg", "-loglevel", "error", "-f", "dshow", "-i", f"audio={dev_name}", "-ar", "16000", "-ac", "1"]
        suffix = ["-f", "s16le", "pipe:1"] if stream else ["-y", "-c:a", "pcm_s16le", WAV]
        return prefix + suffix, dev_name
    if sys.platform == "darwin":
        dev_idx, dev_name = macos_microphone()
        prefix = ["ffmpeg", "-loglevel", "error", "-f", "avfoundation", "-i", f":{dev_idx}", "-ar", "16000", "-ac", "1"]
        suffix = ["-f", "s16le", "pipe:1"] if stream else ["-y", "-c:a", "pcm_s16le", WAV]
        return prefix + suffix, dev_name
    mic = linux_microphone()
    if shutil.which("pw-record"):
        cmd = ["pw-record", "--rate", "16000", "--channels", "1"]
        if stream:
            cmd += ["--format", "s16"]
        if mic:
            cmd += ["--target", mic]
        cmd.append("-" if stream else WAV)
        return cmd, mic
    if stream and not shutil.which("parecord"):
        raise NoMicrophone("pw-record or parecord is required on Linux for streaming microphone input")
    cmd = ["parecord", "--rate=16000", "--channels=1"] + (
        ["--format=s16le", "--raw"] if stream else ["--file-format=wav"]
    )
    if mic:
        cmd.append(f"--device={mic}")
    if not stream:
        cmd.append(WAV)
    return cmd, mic


def pcm_stream_command() -> tuple[list[str], str | None]:
    """Return (argv, mic_label) that streams 16 kHz mono s16le PCM to stdout."""
    return _capture_command(stream=True)


def recorder() -> tuple[list[str], str | None]:
    return _capture_command(stream=False)


def end_recording(sig: int) -> bool:
    try:
        with open(PID) as f:
            pid = int(f.read())
        os.unlink(PID)
    except (OSError, ValueError):
        return False
    try:
        if sys.platform == "win32":
            win_sig = getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM) if sig == signal.SIGINT else signal.SIGTERM
            os.kill(pid, win_sig)
        else:
            os.kill(pid, sig)
        for _ in range(60):
            os.kill(pid, 0)
            time.sleep(0.05)
    except OSError:
        pass
    return True


def start() -> None:
    if sys.platform != "win32":
        os.umask(0o077)
    os.makedirs(STATE, exist_ok=True)
    end_recording(signal.SIGINT)
    try:
        cmd, mic_label = recorder()
    except NoMicrophone as e:
        print(json.dumps({"error": str(e)}))
        sys.exit(1)
    popen_kw: dict = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kw)
    with open(PID, "w") as f:
        f.write(str(proc.pid))
    print(json.dumps({"mic": mic_label}))


def _transcribe_bifrost(wav_bytes: bytes, lang: str | None) -> str:
    if len(wav_bytes) < 5000:
        return ""
    return bifrost_common.gemini_transcribe(wav_bytes, language=lang)


def transcribe_wav_bytes(wav_bytes: bytes) -> str:
    engine = os.environ.get("HERDR_VOICE_STT_ENGINE", "bifrost").lower()
    lang = os.environ.get("HERDR_VOICE_LANGUAGE") or None
    if engine == "whisper":
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tf.write(wav_bytes)
            tmp_path = tf.name
        try:
            return transcribe_audio(tmp_path)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return _transcribe_bifrost(wav_bytes, lang)


def transcribe_audio(wav_path: str) -> str:
    engine = os.environ.get("HERDR_VOICE_STT_ENGINE", "bifrost").lower()
    lang = os.environ.get("HERDR_VOICE_LANGUAGE") or None
    if engine == "whisper":
        from faster_whisper import WhisperModel

        model_name = os.environ.get("HERDR_VOICE_STT_MODEL", "base")
        model = WhisperModel(model_name, device="cpu", compute_type="int8", download_root=MODELS)
        segments, _info = model.transcribe(wav_path, language=lang, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()

    with open(wav_path, "rb") as f:
        return _transcribe_bifrost(f.read(), lang)


def stop() -> None:
    if not end_recording(signal.SIGINT) or not os.path.exists(WAV):
        print(json.dumps({"text": "", "error": "not recording"}))
        return
    try:
        text = transcribe_audio(WAV)
        print(json.dumps({"text": text}))
    except Exception as e:
        print(json.dumps({"text": "", "error": str(e)}), file=sys.stderr)
        print(json.dumps({"text": ""}))
        sys.exit(1)
    finally:
        try:
            os.unlink(WAV)
        except OSError:
            pass


def cancel() -> None:
    end_recording(signal.SIGTERM)
    try:
        os.unlink(WAV)
    except OSError:
        pass


def warmup() -> None:
    if sys.platform == "win32":
        print(f"microphone ready: {windows_microphone()}")
    elif sys.platform == "darwin":
        idx, name = macos_microphone()
        print(f"microphone ready: [{idx}] {name}")
    else:
        print(f"microphone ready: {linux_microphone()}")
    if not bifrost_common.has_tts_api_credentials():
        sys.exit("No Bifrost or Gemini API key found")
    print(f"transcription ready via API ({os.environ.get('HERDR_VOICE_STT_MODEL', bifrost_common.DEFAULT_STT_MODEL)})")


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "start":
        start()
    elif cmd == "stop":
        stop()
    elif cmd == "cancel":
        cancel()
    elif cmd == "warmup":
        warmup()
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
