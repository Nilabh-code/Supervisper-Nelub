"""Frame-level DSP: energy, pitch (autocorrelation), VAD, syllable nuclei."""

from __future__ import annotations

import numpy as np

WIN_S = 0.040
HOP_S = 0.010
F0_MIN = 60.0
F0_MAX = 400.0


def frames(x: np.ndarray, win: int, hop: int) -> np.ndarray:
    if len(x) < win:
        x = np.pad(x, (0, win - len(x)))
    n = 1 + (len(x) - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n)[:, None]
    return x[idx]


def frame_db(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    win, hop = int(WIN_S * sr), int(HOP_S * sr)
    fr = frames(x, win, hop)
    rms = np.sqrt(np.mean(fr * fr, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms + 1e-12)
    times = (np.arange(len(db)) * hop + win / 2) / sr
    return db, times


def f0_track(x: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (f0_hz, periodicity, times). f0 is 0 where unvoiced."""
    win, hop = int(WIN_S * sr), int(HOP_S * sr)
    fr = frames(x, win, hop)
    fr = fr - fr.mean(axis=1, keepdims=True)
    fr = fr * np.hanning(win)

    nfft = 1 << int(np.ceil(np.log2(2 * win)))
    spec = np.fft.rfft(fr, n=nfft)
    ac = np.fft.irfft(spec * np.conj(spec), n=nfft)[:, :win]
    ac = ac / (ac[:, :1] + 1e-12)

    lo = max(2, int(sr / F0_MAX))
    hi = min(win - 2, int(sr / F0_MIN))
    seg = ac[:, lo:hi + 1]
    k = np.argmax(seg, axis=1) + lo
    rows = np.arange(len(k))
    peak = ac[rows, k]

    a, b, c = ac[rows, k - 1], ac[rows, k], ac[rows, k + 1]
    denom = a - 2 * b + c
    delta = np.where(np.abs(denom) > 1e-9, 0.5 * (a - c) / denom, 0.0)
    delta = np.clip(delta, -0.5, 0.5)

    f0 = sr / (k + delta)
    voiced = (peak > 0.30) & (f0 >= F0_MIN) & (f0 <= F0_MAX)
    f0 = np.where(voiced, f0, 0.0)
    times = (np.arange(len(f0)) * hop + win / 2) / sr
    return f0, peak, times


def smooth(x: np.ndarray, width: int) -> np.ndarray:
    if width < 2 or len(x) < width:
        return x
    k = np.ones(width) / width
    pad = width // 2
    return np.convolve(np.pad(x, (pad, pad), mode="edge"), k, mode="same")[pad:pad + len(x)]


def vad(db: np.ndarray, voiced: np.ndarray) -> np.ndarray:
    floor = float(np.percentile(db, 10))
    # Absolute floor: a fan or a hiss can be 10 dB above the noise floor and still
    # be far below speech. Without this gate, noise becomes "syllables".
    gate = max(floor + 8.0, min(-52.0, floor + 22.0))
    loud = db > gate
    return loud | (voiced & (db > gate - 4.0))


def segments(mask: np.ndarray, hop: float) -> list[tuple[int, int]]:
    """Return (start, end) frame pairs for runs of True."""
    if not mask.any():
        return []
    edges = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    starts = np.where(edges == 1)[0]
    ends = np.where(edges == -1)[0]
    return list(zip(starts.tolist(), ends.tolist()))


def syllable_nuclei(db: np.ndarray, mask: np.ndarray, hop: float,
                    voiced: np.ndarray | None = None) -> np.ndarray:
    """Indices of energy peaks that look like syllables.

    A peak only counts when it is inside speech and on a voiced frame: steady
    broadband noise produces energy peaks too, but they are not syllables.
    """
    if len(db) < 5:
        return np.array([], dtype=int)
    env = smooth(db, 5)
    floor = float(np.percentile(db, 10))
    if voiced is not None and len(voiced) == len(db):
        voiced_at = voiced
    else:
        voiced_at = np.ones(len(db), dtype=bool)

    cand = []
    for i in range(1, len(env) - 1):
        if not mask[i] or env[i] < floor + 8.0 or not voiced_at[i]:
            continue
        if env[i] >= env[i - 1] and env[i] > env[i + 1]:
            cand.append(i)
    if not cand:
        return np.array([], dtype=int)

    # Enforce a minimum spacing of 120 ms, keeping the louder peak.
    min_gap = max(1, int(round(0.12 / hop)))
    kept: list[int] = []
    for i in cand:
        if kept and i - kept[-1] < min_gap:
            if env[i] > env[kept[-1]]:
                kept[-1] = i
            continue
        kept.append(i)
    return np.array(kept, dtype=int)
