# Supervisper Sense

Live prosody analysis for Superwhisper: **pitch, pace, energy, pauses, and how
they change while you speak** — the measurable half of "emotion".

This is our code. It reads the microphone through PipeWire (a second client can
read alongside Superwhisper), or any audio file, and never sends audio anywhere.

## Run

```bash
cd sense
uv venv && uv pip install -e .
.venv/bin/sense analyze /opt/superwhisper/assets/self-check.wav
.venv/bin/sense analyze talk.ogg --json
.venv/bin/sense live                 # real-time meter, Ctrl-C to stop
.venv/bin/sense live --seconds 10 --json
.venv/bin/sense live --device alsa_input.usb-...
.venv/bin/sense stream               # JSONL frames for the HUD, only while dictating
.venv/bin/sense history              # one summary line per past dictation
```

`live` prints a meter line at 5 Hz (level, pitch, syll/min, arousal) and flags
arousal jumps as events.

`stream` asks `superwhisper status` whether the daemon is **recording**, opens
the microphone only then, emits `start` / `frame` / `stop` JSON lines, and
appends a summary of each dictation to
`~/.local/share/supervisper/prosody.jsonl`. Use `--no-remember` to keep it
ephemeral, `--demo` for synthetic frames.

`history` reads that store and shows duration, pitch, syllable rate and arousal
per dictation, plus the trend across them.

The HUD itself lives in `../hud/` (Quickshell layer surface).

## What it measures

| Metric | Method |
|---|---|
| Pitch (F0) | FFT autocorrelation per 40 ms frame, 10 ms hop, 60–400 Hz, parabolic peak refine |
| Pitch variation | sd, coefficient of variation, p10–p90 range in semitones, slope (Hz/s), jitter |
| Pace | syllable nuclei: energy-envelope peaks ≥ 6 dB above floor, ≥ 120 ms apart |
| Energy | RMS in dB, sd (dynamic range) |
| Pauses | gaps ≥ 250 ms between speech segments, pause ratio |
| Activity | energy above an absolute gate (≥ −52 dB) plus voicing, so fans and hiss are not "speech" |
| Change detection | ≥ 2 semitones pitch step or ≥ 6 dB level step per second bucket |

`analyze` returns JSON: totals, a 1-second `timeline`, and a `changes` list.

## Accuracy

Pitch is checked against synthetic tones: 100 → 102.1 Hz, 120 → 121.8,
220 → 221.0, 300 → 300.7, and a 90→200 Hz exponential glide returns a median of
136 Hz (analytic median 134). Analysis runs at ~400× real time (12 ms for 4.7 s).

Pace is an estimate from syllable peaks, not from ASR word timing: expect ±15%.

## About "emotion"

`affect.arousal` (calm → engaged → animated → intense) is a logistic blend of
pitch variation, pace, loudness variation and speech density. It is honest about
being a **prosody heuristic**: it says how animated someone sounds, not how they
feel. `valence` is much weaker (pitch range + rising/falling contour + pauses)
and is labelled low-confidence on purpose.

A real emotion classifier (wav2vec2/ONNX) is a later step and needs calibration
on the speaker — otherwise it reports the model's bias, not the person's state.

## Limits

- Single-clip arousal uses absolute thresholds; a per-speaker baseline is needed
  before comparing across people or sessions.
- Overlapping speech, whispering and strong background noise degrade pace counts.
- 16 kHz mono; resampling for files, direct capture for live.
- No diarisation: one voice at a time is assumed.
