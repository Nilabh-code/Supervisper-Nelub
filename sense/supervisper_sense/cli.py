"""CLI: `sense analyze <file>` and `sense live`."""

from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from . import audio, dsp, prosody

SR = audio.TARGET_SR


def cmd_analyze(args: argparse.Namespace) -> int:
    x = audio.load_audio(args.file)
    if len(x) == 0:
        print("no audio", file=sys.stderr)
        return 1
    report = prosody.analyze(x, SR, text=args.text)
    print(json.dumps(report, indent=2) if args.json else prosody.render(report))
    return 0


def _spawn_capture(device: str | None):
    if shutil.which("parec"):
        cmd = ["parec", "--format=float32le", "--rate=%d" % SR, "--channels=1",
               "--latency-msec=20"]
        if device:
            cmd.append("--device=" + device)
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if proc.poll() is None:
            return proc
    if shutil.which("pw-record"):
        cmd = ["pw-record", "--format=f32", "--rate=%d" % SR, "--channels=1", "-"]
        if device:
            cmd += ["--target", device]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    raise RuntimeError("neither parec nor pw-record is available")


def _meter(db: float) -> str:
    n = 0 if db <= -60 else min(10, int((db + 60) / 6))
    return "█" * n + "░" * (10 - n)


def cmd_live(args: argparse.Namespace) -> int:
    block_s = 0.2
    block = int(SR * block_s)
    window = collections.deque(maxlen=int(SR * args.window))

    try:
        proc = _spawn_capture(args.device)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1

    start = time.monotonic()
    last_arousal = None
    events: list[dict] = []
    buf = np.zeros(0, dtype=np.float32)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    try:
        while True:
            chunk = proc.stdout.read(block * 4)
            if not chunk:
                break
            buf = np.frombuffer(chunk, dtype="<f4").astype(np.float32)
            window.extend(buf.tolist())
            elapsed = time.monotonic() - start
            if len(window) < SR // 2:
                continue

            x = np.asarray(window, dtype=np.float32)
            report = prosody.analyze(x, SR)
            aff = report["affect"]
            pitch = report["pitch"]["mean_hz"]
            level = report["energy"]["mean_db"] or -60.0
            rate = report["pace"]["syllables_per_min"]

            line = (f"\r{_meter(level)} {level:6.1f} dB   {pitch:5.0f} Hz   "
                    f"{rate:4.0f} syl/min   arousal {aff['arousal']:.2f} {aff['label']:<8}"
                    f"   {elapsed:5.1f}s")
            sys.stdout.write(line + "   ")
            sys.stdout.flush()

            if last_arousal is not None and abs(aff["arousal"] - last_arousal) >= args.jump:
                direction = "up" if aff["arousal"] > last_arousal else "down"
                events.append({"t": round(elapsed, 1), "key": "arousal",
                               "delta": round(aff["arousal"] - last_arousal, 3),
                               "direction": direction, "label": aff["label"]})
            last_arousal = aff["arousal"]

            if args.seconds and elapsed >= args.seconds:
                break
    except KeyboardInterrupt:
        sys.stdout.write("\r" + " " * 100 + "\r")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()

    sys.stdout.write("\n")
    if events:
        print("changes: " + ", ".join(
            f"{e['t']}s {e['key']} {e['direction']} ({e['delta']:+.2f})" for e in events
        ))
    if args.json and len(window):
        final = prosody.analyze(np.asarray(window, dtype=np.float32), SR)
        final["live_events"] = events
        print(json.dumps(final, indent=2))
    return 0


def _phase_active(status_cmd: str) -> bool:
    """Ask Superwhisper whether it is busy, tolerating a missing/broken install."""
    try:
        out = subprocess.run(status_cmd, shell=True, capture_output=True, text=True, timeout=3)
        data = json.loads(out.stdout)
    except Exception:
        return False
    return str(data.get("phase", "idle")).lower() not in ("idle", "")


def _status_json(status_cmd: str) -> dict:
    try:
        out = subprocess.run(status_cmd, shell=True, capture_output=True, text=True, timeout=3)
        return json.loads(out.stdout)
    except Exception:
        return {}


def _store_path() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "supervisper" / "prosody.jsonl"


def _append_store(entry: dict) -> None:
    path = _store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _read_store() -> list[dict]:
    path = _store_path()
    if not path.exists():
        return []
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return rows


def _demo_frame(t: float) -> dict:
    import math
    pitch = 150 + 55 * math.sin(t * 1.7) + 18 * math.sin(t * 5.3)
    level = -26 + 7 * math.sin(t * 2.3)
    arousal = 0.5 + 0.28 * math.sin(t * 1.1)
    label = "intense" if arousal >= 0.8 else "animated" if arousal >= 0.6 else "engaged" if arousal >= 0.35 else "calm"
    return {"pitch_hz": round(pitch, 1), "level_db": round(level, 1),
            "syll_per_min": round(180 + 70 * math.sin(t * 3.1)),
            "arousal": round(arousal, 3), "label": label, "voiced_ratio": 0.8}


def cmd_stream(args: argparse.Namespace) -> int:
    """JSONL stream for the HUD: one `frame` line per sample, gated on dictation."""
    block = max(1, int(SR / args.rate_hz))
    window = collections.deque(maxlen=int(SR * args.window))
    start = time.monotonic()
    proc = None
    last_active = 0.0
    last_poll = -1.0
    last_state = None
    frames = 0

    def emit(obj):
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()

    try:
        while True:
            now = time.monotonic()
            elapsed = now - start

            if args.demo:
                last_active = now
            elif now - last_poll >= 0.4:
                if _phase_active(args.dictating_cmd):
                    last_active = now
                last_poll = now

            want = last_active > 0 and (now - last_active) < args.tail
            if want and proc is None:
                if args.demo:
                    proc = "demo"
                else:
                    proc = _spawn_capture(args.device)
                emit({"type": "start", "t": round(elapsed, 2)})
                last_state = "dictating"
                frames = 0
            elif not want and proc is not None:
                proc = None
                report = prosody.analyze(np.asarray(window, dtype=np.float32), SR) if len(window) > SR // 4 else None
                emit({"type": "stop", "t": round(elapsed, 2), "frames": frames, "report": report})
                if (report and not args.demo and args.remember
                        and report["speech_s"] >= 0.5):
                    status = _status_json(args.dictating_cmd)
                    _append_store({
                        "at": round(time.time(), 3),
                        "session_id": status.get("session_id"),
                        "audio_s": round(report["duration_s"], 2),
                        "pitch_hz": report["pitch"]["mean_hz"],
                        "pitch_range_st": report["pitch"]["range_semitones"],
                        "syllables_per_min": report["pace"]["syllables_per_min"],
                        "arousal": report["affect"]["arousal"],
                        "label": report["affect"]["label"],
                        "valence": report["affect"]["valence"],
                        "changes": len(report["changes"]),
                    })
                last_state = "idle"

            if proc is None:
                if last_state != "idle":
                    emit({"type": "state", "dictating": False})
                    last_state = "idle"
                time.sleep(0.05)
            else:
                if proc == "demo":
                    time.sleep(1.0 / args.rate_hz)
                    frame = _demo_frame(elapsed)
                else:
                    chunk = proc.stdout.read(block * 4)
                    if not chunk:
                        proc = None
                        continue
                    window.extend(np.frombuffer(chunk, dtype="<f4").astype(np.float32).tolist())
                    if len(window) < SR // 4:
                        continue
                    rep = prosody.analyze(np.asarray(window, dtype=np.float32), SR)
                    frame = {
                        "pitch_hz": rep["pitch"]["mean_hz"],
                        "level_db": rep["energy"]["mean_db"] if rep["energy"]["mean_db"] is not None else -60.0,
                        "syll_per_min": rep["pace"]["syllables_per_min"],
                        "arousal": rep["affect"]["arousal"],
                        "label": rep["affect"]["label"],
                        "voiced_ratio": rep["speech_ratio"],
                    }
                frames += 1
                emit({"type": "frame", "t": round(elapsed, 2), **frame})

            if args.seconds and elapsed >= args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        if proc not in (None, "demo"):
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    rows = _read_store()[-args.limit:]
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if not rows:
        print("no dictations recorded yet — run `sense stream` (the HUD does this)")
        return 0
    print(f"{'when':<17} {'s':>5} {'pitch':>7} {'syl/min':>8} {'arousal':>8}  label")
    for r in rows:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("at", 0)))
        print(f"{when:<17} {r.get('audio_s', 0):>5.1f} "
              f"{r.get('pitch_hz', 0):>6.0f}  {r.get('syllables_per_min', 0):>7.0f} "
              f"{r.get('arousal', 0):>8.2f}  {r.get('label', '?')}")
    arr = np.array([r.get("arousal", 0.0) for r in rows])
    if len(arr) >= 2:
        slope = float(np.polyfit(np.arange(len(arr)), arr, 1)[0])
        trend = "rising" if slope > 0.01 else "falling" if slope < -0.01 else "steady"
        print(f"\n{len(arr)} dictations  arousal mean {arr.mean():.2f}  "
              f"range {arr.min():.2f}–{arr.max():.2f}  trend {trend}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="sense", description="Prosody analysis for Superwhisper")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="analyse an audio file")
    a.add_argument("file")
    a.add_argument("--json", action="store_true")
    a.add_argument("--text", help="transcript, for reference only")
    a.set_defaults(func=cmd_analyze)

    l = sub.add_parser("live", help="analyse the microphone in real time")
    l.add_argument("--device", help="PipeWire/Pulse source name")
    l.add_argument("--seconds", type=float, default=0, help="stop after N seconds (0 = forever)")
    l.add_argument("--window", type=float, default=3.0, help="analysis window in seconds")
    l.add_argument("--jump", type=float, default=0.15, help="arousal change that counts as an event")
    l.add_argument("--json", action="store_true")
    l.set_defaults(func=cmd_live)

    s = sub.add_parser("stream", help="JSONL stream for the HUD, only while dictating")
    s.add_argument("--device")
    s.add_argument("--rate-hz", type=float, default=10.0)
    s.add_argument("--window", type=float, default=1.5)
    s.add_argument("--tail", type=float, default=1.2, help="keep the mic open this long after dictation")
    s.add_argument("--dictating-cmd", default="superwhisper status",
                   help="command whose JSON 'phase' says whether Superwhisper is busy")
    s.add_argument("--demo", action="store_true", help="synthetic frames, for screenshots")
    s.add_argument("--remember", action="store_true", default=True,
                   help="append each dictation's prosody to the history store")
    s.add_argument("--no-remember", dest="remember", action="store_false")
    s.add_argument("--seconds", type=float, default=0)
    s.set_defaults(func=cmd_stream)

    h = sub.add_parser("history", help="prosody summaries of past dictations")
    h.add_argument("--limit", type=int, default=20)
    h.add_argument("--json", action="store_true")
    h.set_defaults(func=cmd_history)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
