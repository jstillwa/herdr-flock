#!/usr/bin/env python3
"""Setup, readiness checks, BPE keyword encoding, and chime helpers for wake.py."""

from __future__ import annotations

import collections
import concurrent.futures
import glob
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bifrost_common
import listen
import voice_routing

DATA = bifrost_common.data_dir()
STATE = os.path.join(DATA, "state")
MODELS = os.path.join(DATA, "models")
VENV = os.path.join(DATA, "venv")
WAKE_PID = os.path.join(STATE, "wake.pid")
WAKE_CHIME = os.path.join(STATE, "wake-chime.wav")

DEFAULT_WAKE_PHRASE = voice_routing.DEFAULT_WAKE_PHRASE
expand_wake_phrases = voice_routing.expand_wake_phrases
strip_wake_prefix = voice_routing.strip_wake_prefix
_HERDR_KWS_ALIASES: tuple[str, ...] = ("herder", "herdr")
MODEL_NAME = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{MODEL_NAME}.tar.bz2"


def venv_python(venv_dir: str | None = None) -> str:
    root = venv_dir or VENV
    if sys.platform == "win32":
        return os.path.join(root, "Scripts", "python.exe")
    return os.path.join(root, "bin", "python")


def model_dir(models_root: str | None = None) -> str:
    return os.path.join(models_root or MODELS, MODEL_NAME)


def _pick_onnx(mdir: str, prefix: str) -> str | None:
    int8 = sorted(glob.glob(os.path.join(mdir, f"{prefix}*.int8.onnx")))
    if int8:
        return int8[0]
    plain = sorted(glob.glob(os.path.join(mdir, f"{prefix}*.onnx")))
    return plain[0] if plain else None


def model_files(mdir: str | None = None) -> dict[str, str] | None:
    root = mdir or model_dir()
    tokens = os.path.join(root, "tokens.txt")
    bpe = os.path.join(root, "bpe.model")
    enc = _pick_onnx(root, "encoder")
    dec = _pick_onnx(root, "decoder")
    joi = _pick_onnx(root, "joiner")
    if all(p and os.path.isfile(p) for p in (tokens, bpe, enc, dec, joi)):
        return {
            "tokens": tokens,
            "bpe": bpe,
            "encoder": enc or "",
            "decoder": dec or "",
            "joiner": joi or "",
        }
    return None


def has_sherpa(py_path: str | None = None) -> bool:
    exe = py_path or venv_python()
    if not os.path.isfile(exe):
        return False
    try:
        r = subprocess.run(
            [exe, "-c", "import sherpa_onnx, sentencepiece"],
            check=False,
            capture_output=True,
            timeout=10,
            **bifrost_common.popen_hidden(),
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def is_pid_running(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pid_alive(pid_path: str) -> int | None:
    try:
        with open(pid_path, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    return pid if is_pid_running(pid) else None


def estimate_stationary_floor(window: collections.deque[float] | list[float], current_noise: float) -> float | None:
    """Estimate an elevated stationary ambient noise floor from recent chunk RMS values.

    Only adapts upward when sustained frames stay steady (low dynamic range),
    so transient or modulated speech does not pull the noise floor up.
    """
    if len(window) < 15:
        return None
    ordered = sorted(window)
    n = len(ordered)
    p20 = ordered[int(0.2 * (n - 1))]
    p80 = ordered[int(0.8 * (n - 1))]
    if p20 <= current_noise * 1.15 or p80 > p20 * 1.65:
        return None
    return max(40.0, min(900.0, p20))


class StreamingAGC:
    """Pure-stdlib noise-gated streaming AGC with holdover and soft limiting."""

    def __init__(
        self,
        target_rms: float = 4500.0,
        min_gain: float = 1.0,
        max_gain: float = 10.0,
        attack: float = 0.65,
        release: float = 0.08,
        hold_chunks: int = 8,
        noise_init: float = 120.0,
        speech_ratio: float = 1.9,
        soft_knee: float = 22000.0,
    ) -> None:
        self.target_rms = target_rms
        self.min_gain = min_gain
        self.max_gain = max_gain
        self.attack = attack
        self.release = release
        self.hold_chunks = hold_chunks
        self.noise_rms = noise_init
        self.speech_ratio = speech_ratio
        self.soft_knee = soft_knee
        self.gain = min_gain
        self.peak_rms = 0.0
        self._hold = 0
        self._rms_window: collections.deque[float] = collections.deque(maxlen=25)

    def reset_peak(self) -> float:
        peak = self.peak_rms
        self.peak_rms = 0.0
        return peak

    def _soft_limit(self, x: float) -> float:
        ax = abs(x)
        if ax <= self.soft_knee:
            return x
        span = 32767.0 - self.soft_knee
        limited = self.soft_knee + span * math.tanh((ax - self.soft_knee) / span)
        return limited if x >= 0.0 else -limited

    def process(self, chunk: bytes) -> tuple[list[float], float, float]:
        """Return (normalized_floats, raw_chunk_rms, applied_gain)."""
        n = len(chunk) // 2
        if n <= 0:
            return [], 0.0, self.gain
        samples = struct.unpack(f"<{n}h", chunk[: n * 2])
        rms = math.sqrt(sum(s * s for s in samples) / n)
        self.peak_rms = max(self.peak_rms, rms)
        self._rms_window.append(rms)

        floor_est = estimate_stationary_floor(self._rms_window, self.noise_rms)
        if floor_est is not None:
            self.noise_rms = max(40.0, min(900.0, 0.7 * self.noise_rms + 0.3 * floor_est))

        speech_gate = max(180.0, self.noise_rms * self.speech_ratio)
        prev_gain = self.gain
        if rms >= speech_gate:
            self._hold = self.hold_chunks
            desired = max(self.min_gain, min(self.max_gain, self.target_rms / max(rms, 1.0)))
            alpha = self.attack if desired > self.gain else self.release
            self.gain = self.gain + alpha * (desired - self.gain)
        else:
            if rms < self.noise_rms:
                self.noise_rms = 0.85 * self.noise_rms + 0.15 * rms
            elif floor_est is None:
                self.noise_rms = 0.98 * self.noise_rms + 0.02 * rms
            self.noise_rms = max(40.0, min(900.0, self.noise_rms))
            if self._hold > 0:
                self._hold -= 1
            else:
                self.gain = self.gain + self.release * (self.min_gain - self.gain)

        end_gain = self.gain
        dg = (end_gain - prev_gain) / n
        inv = 1.0 / 32768.0
        floats = [0.0] * n
        for i, s in enumerate(samples):
            g = prev_gain + dg * (i + 1)
            floats[i] = self._soft_limit(s * g) * inv
        return floats, rms, end_gain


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


def write_secure_lines(path: str, lines: list[str]) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + ("\n" if lines else ""))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def kws_keyword_aliases(phrases: list[str]) -> list[str]:
    """Expand wake phrases with empirically tuned phonetic aliases for KWS BPE encoding."""
    expanded = expand_wake_phrases(", ".join(phrases))
    out: list[str] = []
    seen: set[str] = set()

    def add(item: str) -> None:
        cleaned = re.sub(r"\s+", " ", item).strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)

    for phrase in expanded:
        add(phrase)
        if re.search(r"\b(?:herdr|herder)\b", phrase):
            for alias in _HERDR_KWS_ALIASES:
                add(re.sub(r"\b(?:herdr|herder)\b", alias, phrase))
    return out


def write_keywords_file(phrases: list[str], mdir: str, out_path: str) -> list[str]:
    """Encode phrases (plus phonetic KWS aliases) via SentencePiece BPE into keywords.txt."""
    import sentencepiece as spm

    files = model_files(mdir)
    if not files:
        raise FileNotFoundError(f"KWS model files not found in {mdir}")
    sp = spm.SentencePieceProcessor()
    sp.load(files["bpe"])
    expanded = expand_wake_phrases(", ".join(phrases))
    kws_phrases = kws_keyword_aliases(expanded)
    lines: list[str] = []
    for phrase in kws_phrases:
        toks = sp.encode(phrase.upper(), out_type=str)
        if not toks:
            continue
        tag = re.sub(r"\s+", "_", phrase.upper())
        lines.append(f"{' '.join(toks)} @{tag}")
    if not lines:
        raise ValueError("No valid wake-word tokens could be generated")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, out_path)
    return expanded


def ensure_chime_wav(path: str | None = None) -> str:
    """Create a subtle 2-tone chime WAV using pure stdlib if missing."""
    dst = path or WAKE_CHIME
    if os.path.isfile(dst):
        return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    sr = 24000
    notes = [(587.33, 0.065), (880.0, 0.095)]
    frames = bytearray()
    for freq, dur in notes:
        n = int(sr * dur)
        for i in range(n):
            t = i / sr
            env = math.sin(math.pi * (i / max(1, n - 1))) ** 0.7
            val = int(max(-1.0, min(1.0, math.sin(2.0 * math.pi * freq * t) * 0.22 * env)) * 32767)
            frames += struct.pack("<h", val)
    tmp = dst + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    os.replace(tmp, dst)
    return dst


def _create_venv() -> str:
    py = venv_python()
    if os.path.isfile(py):
        return py
    os.makedirs(DATA, exist_ok=True)
    uv = shutil.which("uv")
    if uv:
        for ver in ("3.13", "3.12", "3.11"):
            r = subprocess.run(
                [uv, "venv", "--python", ver, VENV],
                check=False,
                capture_output=True,
                **bifrost_common.popen_hidden(),
            )
            if r.returncode == 0 and os.path.isfile(py):
                return py
    subprocess.run([sys.executable, "-m", "venv", VENV], check=True, **bifrost_common.popen_hidden())
    return py


def _install_packages(py: str) -> bool:
    if has_sherpa(py):
        return True
    uv = shutil.which("uv")
    pkgs = ["sherpa-onnx", "sentencepiece"]
    if uv:
        r = subprocess.run([uv, "pip", "install", "--python", py, *pkgs], check=False, **bifrost_common.popen_hidden())
        if r.returncode == 0 and has_sherpa(py):
            return True
    subprocess.run([py, "-m", "pip", "install", "--upgrade", *pkgs], check=True, **bifrost_common.popen_hidden())
    return has_sherpa(py)


def _safe_extract_tar(tar: tarfile.TarFile, dest: str) -> None:
    dest_abs = os.path.abspath(dest)
    for member in tar.getmembers():
        target = os.path.abspath(os.path.join(dest_abs, member.name))
        if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
            raise ValueError(f"Unsafe archive member path: {member.name}")
    tar.extractall(dest_abs)


def _download_model() -> str:
    mdir = model_dir()
    if model_files(mdir):
        return mdir
    os.makedirs(MODELS, exist_ok=True)
    tmp_dir = tempfile.mkdtemp(prefix="herdr-kws-", dir=MODELS)
    archive = os.path.join(tmp_dir, f"{MODEL_NAME}.tar.bz2")
    try:
        req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "herdr-voice-agent/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp, open(archive, "wb") as out:
            shutil.copyfileobj(resp, out)
        with tarfile.open(archive, "r:bz2") as tar:
            _safe_extract_tar(tar, tmp_dir)
        extracted = os.path.join(tmp_dir, MODEL_NAME)
        if not model_files(extracted):
            raise RuntimeError("Downloaded KWS archive is missing expected ONNX/BPE model files")
        if os.path.isdir(mdir):
            shutil.rmtree(mdir)
        os.replace(extracted, mdir)
        return mdir
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _probe_mic() -> tuple[bool, str | None]:
    try:
        _cmd, mic_label = listen.pcm_stream_command()
        return True, mic_label
    except Exception:
        return False, None


def check_wake(sherpa_verified: bool | None = None) -> dict:
    py = venv_python()
    has_venv = os.path.isfile(py)
    mdir = model_dir()
    model_ok = model_files(mdir) is not None
    if sherpa_verified is not None:
        sherpa_ok = sherpa_verified
        mic_ok, mic_label = _probe_mic()
    elif has_venv:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            sherpa_fut = pool.submit(has_sherpa, py)
            mic_fut = pool.submit(_probe_mic)
            sherpa_ok = sherpa_fut.result()
            mic_ok, mic_label = mic_fut.result()
    else:
        sherpa_ok = False
        mic_ok, mic_label = _probe_mic()
    running_pid = pid_alive(WAKE_PID)
    return {
        "ok": sherpa_ok and model_ok and mic_ok,
        "venv": has_venv,
        "sherpa": sherpa_ok,
        "model": model_ok,
        "mic": mic_ok,
        "mic_label": mic_label,
        "running": running_pid is not None,
        "pid": running_pid,
        "python": py if has_venv else None,
        "model_dir": mdir if model_ok else None,
    }


def setup_wake() -> dict:
    py = _create_venv()
    sherpa_ok = _install_packages(py)
    _download_model()
    ensure_chime_wav()
    return check_wake(sherpa_verified=sherpa_ok)
