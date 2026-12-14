"""Prosody metrics, arousal/valence estimates, and change detection.

The emotional labels here are heuristics over measurable prosody. They are not a
validated emotion classifier: treat them as "how animated does this sound",
not "how does this person feel".
"""

from __future__ import annotations

import numpy as np

from . import dsp

AROUSAL_LABELS = [
    (0.00, "calm"),
    (0.35, "engaged"),
    (0.60, "animated"),
    (0.80, "intense"),
]


def _logistic(x: float) -> float:
    return float(1.0 / (1.0 + np.exp(-x)))


def _label(arousal: float) -> str:
    name = AROUSAL_LABELS[0][1]
    for threshold, label in AROUSAL_LABELS:
        if arousal >= threshold:
            name = label
    return name


def _semitone_range(lo: float, hi: float) -> float:
    if lo <= 0 or hi <= 0:
        return 0.0
    return float(12.0 * np.log2(hi / lo))


def _slope(times: np.ndarray, values: np.ndarray) -> float:
    if len(values) < 3:
        return 0.0
    a, b = np.polyfit(times, values, 1)
    return float(a)


def _jitter(f0: np.ndarray) -> float:
    """Mean absolute frame-to-frame pitch change, relative to mean pitch."""
    v = f0[f0 > 0]
    if len(v) < 3:
        return 0.0
    d = np.abs(np.diff(v))
    return float(np.mean(d[d < 50.0]) / (np.mean(v) + 1e-9)) if np.any(d < 50.0) else 0.0


def arousal_from(cv: float, rate: float, loud_sd: float, speech_ratio: float) -> float:
    quiet = _logistic((cv - 0.20) / 0.07)
    fast = _logistic((rate - 4.2) / 1.1)
    dynamic = _logistic((loud_sd - 4.0) / 2.5)
    dense = _logistic((speech_ratio - 0.6) / 0.2)
    a = 0.40 * quiet + 0.30 * fast + 0.20 * dynamic + 0.10 * dense
    return float(np.clip(a, 0.0, 1.0))


def analyze(x: np.ndarray, sr: int, text: str | None = None) -> dict:
    hop = dsp.HOP_S
    db, _ = dsp.frame_db(x, sr)
    f0, periodicity, times = dsp.f0_track(x, sr)
    mask = dsp.vad(db, f0 > 0)
    segs = dsp.segments(mask, hop)

    speech_s = float(sum(e - s for s, e in segs) * hop)
    duration_s = float(len(x) / sr)
    voiced = (f0 > 0) & mask
    f0v = f0[voiced]
    dbv = db[mask]

    # Pace
    nuclei = dsp.syllable_nuclei(db, mask, hop, voiced=f0 > 0)
    syllables = int(len(nuclei))
    if len(f0) and float(np.mean(f0 > 0)) < 0.12:
        syllables = 0
    syllable_rate = (syllables / speech_s * 60.0) if speech_s > 0.2 else 0.0

    # Pitch
    if len(f0v) >= 3:
        mean_f0 = float(np.mean(f0v))
        sd_f0 = float(np.std(f0v))
        p10, p90 = (float(v) for v in np.percentile(f0v, [10, 90]))
        cv = sd_f0 / (mean_f0 + 1e-9)
        slope = _slope(times[voiced], f0v)
    else:
        mean_f0 = sd_f0 = p10 = p90 = cv = slope = 0.0

    # Pauses
    gaps = [(segs[i + 1][0] - segs[i][1]) * hop for i in range(len(segs) - 1)]
    pauses = [g for g in gaps if g >= 0.25]
    pause_ratio = (sum(pauses) / duration_s) if duration_s > 0 else 0.0

    loud_sd = float(np.std(dbv)) if len(dbv) else 0.0
    speech_ratio = speech_s / duration_s if duration_s > 0 else 0.0

    arousal = arousal_from(cv, syllable_rate / 60.0, loud_sd, speech_ratio)
    # A window that is mostly silence or noise should not read as "intense".
    arousal *= 0.5 + 0.5 * min(1.0, speech_ratio / 0.5)
    semitones = _semitone_range(p10, p90)

    valence = 0.5 + 0.22 * np.tanh((semitones - 8.0) / 6.0)
    valence += 0.12 if slope > 0 else -0.12
    valence -= 0.20 * min(pause_ratio * 2.0, 1.0)
    valence = float(np.clip(valence, 0.0, 1.0))

    timeline = _timeline(times, f0, db, mask, hop, duration_s, syllables)
    changes = _changes(timeline)

    return {
        "duration_s": round(duration_s, 2),
        "speech_s": round(speech_s, 2),
        "speech_ratio": round(speech_ratio, 3),
        "words_estimate": int(round(syllables / 1.45)) if syllables else 0,
        "text": text,
        "pitch": {
            "mean_hz": round(mean_f0, 1),
            "sd_hz": round(sd_f0, 1),
            "cv": round(cv, 3),
            "p10_hz": round(p10, 1),
            "p90_hz": round(p90, 1),
            "range_semitones": round(semitones, 1),
            "slope_hz_per_s": round(slope, 2),
            "jitter": round(_jitter(f0), 4),
        },
        "pace": {
            "syllables": syllables,
            "syllables_per_s": round(syllable_rate / 60.0, 2),
            "syllables_per_min": round(syllable_rate, 0),
            "words_per_min": round(syllable_rate / 1.45, 0) if syllable_rate else 0.0,
        },
        "energy": {
            "mean_db": round(float(np.mean(dbv)), 1) if len(dbv) else None,
            "sd_db": round(loud_sd, 1),
        },
        "pauses": {
            "count": len(pauses),
            "mean_s": round(float(np.mean(pauses)), 2) if pauses else 0.0,
            "ratio": round(pause_ratio, 3),
        },
        "affect": {
            "arousal": round(arousal, 3),
            "label": _label(arousal),
            "valence": round(valence, 3),
            "valence_label": "negative" if valence < 0.4 else ("positive" if valence > 0.6 else "neutral"),
            "confidence": "low",
            "method": "prosody heuristic (pitch variation, pace, loudness, pauses)",
        },
        "timeline": timeline,
        "changes": changes,
    }


def _timeline(times, f0, db, mask, hop, duration_s, total_syllables) -> list[dict]:
    out = []
    if duration_s <= 0:
        return out
    bucket = 1.0
    n = int(np.ceil(duration_s / bucket))
    for i in range(n):
        lo, hi = i * bucket, (i + 1) * bucket
        sel = (times >= lo) & (times < hi)
        if not sel.any():
            continue
        f = f0[sel]
        fv = f[f > 0]
        m = mask[sel]
        d = db[sel]
        voiced_ratio = float(np.mean(m)) if len(m) else 0.0
        pitch = float(np.median(fv)) if len(fv) else 0.0
        level = float(np.mean(d[m])) if m.any() else float(np.mean(d))
        syll = int(total_syllables * voiced_ratio)
        out.append({
            "t": round(lo, 1),
            "pitch_hz": round(pitch, 1),
            "level_db": round(level, 1),
            "voiced_ratio": round(voiced_ratio, 2),
            "syllables": syll,
        })
    return out


def _changes(timeline: list[dict]) -> list[dict]:
    """Flag large step changes in pitch or level between one-second buckets."""
    out = []
    for prev, cur in zip(timeline, timeline[1:]):
        p0, p1 = prev.get("pitch_hz", 0), cur.get("pitch_hz", 0)
        if p0 > 0 and p1 > 0:
            semis = 12.0 * np.log2(p1 / p0)
            if abs(semis) >= 2.0:
                out.append({
                    "t": cur["t"], "kind": "pitch",
                    "delta_semitones": round(float(semis), 1),
                    "direction": "up" if semis > 0 else "down",
                })
        d0, d1 = prev.get("level_db", 0), cur.get("level_db", 0)
        if abs(d1 - d0) >= 6.0:
            out.append({
                "t": cur["t"], "kind": "level",
                "delta_db": round(float(d1 - d0), 1),
                "direction": "louder" if d1 > d0 else "quieter",
            })
    return out


def render(report: dict) -> str:
    p, pace, aff = report["pitch"], report["pace"], report["affect"]
    lines = [
        f"{report['duration_s']:.1f}s  ({report['speech_s']:.1f}s speech, {report['speech_ratio'] * 100:.0f}%)",
        f"pitch   {p['mean_hz']:.0f} Hz  sd {p['sd_hz']:.0f}  range {p['range_semitones']:.1f} st  "
        f"slope {p['slope_hz_per_s']:+.1f} Hz/s  jitter {p['jitter']:.3f}",
        f"pace    {pace['syllables']} syllables  {pace['syllables_per_min']:.0f}/min  "
        f"(~{pace['words_per_min']:.0f} wpm)",
        f"energy  {report['energy']['mean_db']} dB  sd {report['energy']['sd_db']}  "
        f"pauses {report['pauses']['count']} ({report['pauses']['ratio'] * 100:.0f}%)",
        f"affect  arousal {aff['arousal']:.2f} ({aff['label']})  "
        f"valence {aff['valence']:.2f} ({aff['valence_label']})",
    ]
    if report["changes"]:
        lines.append("changes " + ", ".join(
            f"{c['t']:.0f}s {c['kind']} {c.get('direction')}" for c in report["changes"][:8]
        ))
    return "\n".join(lines)
