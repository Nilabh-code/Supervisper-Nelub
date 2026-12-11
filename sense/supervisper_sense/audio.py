"""Audio loading: WAV natively, anything else through ffmpeg."""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import numpy as np

TARGET_SR = 16000


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        width = w.getsampwidth()
        rate = w.getframerate()
        raw = w.readframes(w.getnframes())

    if width == 1:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        v = np.where(v & 0x800000, v - 0x1000000, v)
        x = v.astype(np.float32) / 8388608.0
    elif width == 4:
        x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"unsupported sample width: {width}")

    if channels > 1:
        x = x.reshape(-1, channels).mean(axis=1)
    return x.astype(np.float32), rate


def resample(x: np.ndarray, sr: int, target: int = TARGET_SR) -> np.ndarray:
    if sr == target or len(x) == 0:
        return x
    n = int(round(len(x) * target / sr))
    src_t = np.arange(len(x)) / sr
    dst_t = np.arange(n) / target
    return np.interp(dst_t, src_t, x).astype(np.float32)


def load_audio(path: str | Path, target: int = TARGET_SR) -> np.ndarray:
    """Return mono float32 audio at `target` Hz."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        x, sr = read_wav(path)
    else:
        proc = subprocess.run(
            ["ffmpeg", "-v", "quiet", "-i", str(path), "-f", "f32le", "-ac", "1",
             "-ar", str(target), "-"],
            capture_output=True, check=True,
        )
        x = np.frombuffer(proc.stdout, dtype="<f4").astype(np.float32)
        sr = target
    return resample(x, sr, target)
