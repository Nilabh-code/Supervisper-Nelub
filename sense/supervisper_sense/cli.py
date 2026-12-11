"""CLI: `sense analyze <file>` and `sense live`."""

from __future__ import annotations

import argparse
import collections
import json
import shutil
import signal
import subprocess
import sys
import time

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

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
