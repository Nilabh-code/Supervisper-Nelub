# Supervisper-Nelub

A snapshot of the **Superwhisper** install on this PC, taken 2026-12-11, plus
**Supervisper** — a small MIT launcher that opens it, and **Supervisper Sense**,
a prosody HUD that shows pitch, pace and arousal while you dictate.

![Superwhisper's settings window, opened by Supervisper](docs/screenshots/configuration.png)

![The prosody HUD: pitch ribbon, syllable rate and arousal](docs/screenshots/hud.png)

A straight copy of `/opt/superwhisper` — 110 files, 198 MB — plus the two small
files outside that folder which launch and supervise it (`packaging/`), and the
launcher source in `launcher/`.

> **This is not my software.** Superwhisper is a commercial dictation product by
> GoodAfternoon (superwhisper.com). The binaries here are proprietary and are
> included only as a personal backup of a licensed install. The one open-source
> piece shipped by them is the Omarchy bar panel, MIT licensed — see `NOTICE.md`.
> The launcher under `launcher/` and the engine under `sense/` are mine, MIT.

## Download

Releases carry the **launcher and the analysis engine** — no vendor binaries, no
models:

| Platform | Asset | Needs |
|---|---|---|
| Linux x86-64 | `Supervisper-0.2.0-x86_64.AppImage` | Superwhisper installed (`/opt/superwhisper`), Quickshell for the HUD |
| macOS 12+ | `Supervisper-0.2.0.dmg` | Superwhisper in `/Applications` |

The launcher finds Superwhisper, starts its user service if it is stopped, opens
the official settings window, and starts the HUD in the background (Linux).
If Superwhisper is missing it says so and opens the download page instead.

```bash
chmod +x Supervisper-0.2.0-x86_64.AppImage
./Supervisper-0.2.0-x86_64.AppImage          # window + HUD
./Supervisper-0.2.0-x86_64.AppImage --hud    # HUD only
./Supervisper-0.2.0-x86_64.AppImage --stop   # stop the HUD
./Supervisper-0.2.0-x86_64.AppImage --status # daemon JSON
```

The HUD is a Quickshell layer surface: transparent, click-through, and visible
only while Superwhisper is recording. `SUPERVISPER_HUD=0` disables it.

On macOS the bundle is **unsigned**: first launch is right-click → **Open**, or

```bash
xattr -dr com.apple.quarantine /Applications/Supervisper.app
```

macOS ships the launcher only; the HUD is Linux/Quickshell for now. The engine
itself is portable and can be run from source on macOS (`cd sense && uv venv &&
uv pip install -e .`).

## Build the launcher

```bash
# Linux AppImage (needs appimagetool + mksquashfs + ImageMagick; freezes sense
# with PyInstaller if sense/build/dist/sense is missing)
launcher/build-linux.sh

# macOS .app + .dmg, built on Linux (needs hfsprogs and libdmg-hfsplus)
launcher/build-macos.sh
```

`launcher/build-macos.sh` takes `MKFS_HFSPLUS`, `HFSPLUS` and `DMG_TOOL` if the
three tools are not on `PATH`; it produces an unsigned bundle, and code-signing
still has to happen on a Mac with a Developer ID.

## Supervisper Sense — prosody engine

`sense/` is the "immersive" layer: a local engine that reads the microphone
alongside Superwhisper and measures **pitch, pace, energy, pauses and their
changes**, turning that into an arousal estimate. The HUD in the AppImage is
just a view onto it.

```bash
cd sense && uv venv && uv pip install -e .
.venv/bin/sense analyze /opt/superwhisper/assets/self-check.wav
.venv/bin/sense live --seconds 10      # terminal meter
.venv/bin/sense stream                 # JSONL, only while superwhisper records
.venv/bin/sense history                # per-dictation summaries
```

`stream` polls `superwhisper status`, opens the mic only while the daemon is
recording, and appends a one-line summary of each dictation to
`~/.local/share/supervisper/prosody.jsonl` (`--no-remember` opts out). No audio
is written or sent anywhere.

Pitch is validated against synthetic tones (100 Hz → 102.1, 220 → 221.0,
90→200 Hz glide → median 136 vs analytic 134) and runs ~400× faster than real
time. Pace is syllable-nuclei based (±15%); "emotion" is explicitly a prosody
heuristic, not a classifier — see `sense/README.md`.

Sample output: `docs/sense-sample.json`. Screenshot: `docs/screenshots/hud.png`.

## Snapshot

| | |
|---|---|
| Product | Superwhisper — dictation / speech-to-text |
| Version | 1.4.1 |
| Build commit | `6868ca0326a1cdce532667b9016389d644a3a863` |
| Target | `x86_64-unknown-linux-gnu` |
| Build profile | `portable-vulkan` |
| Source path | `/opt/superwhisper` |
| Contents | 110 files + 1 symlink, ~198 MB |
| Integrity | `sha256sum -c SHA256SUMS` |
| Offline models | **not** included (~2.6 GB, see below) |

## What Superwhisper does

Push-to-talk dictation for Linux that pastes text into whatever has focus.

- **Three processing modes** — `offline` (Cohere Transcribe + S1 Mini, ~2.2 GB),
  `offline_lite` (Parakeet v3, smaller), and `cloud` (all 103 languages, free
  tier available). Offline never leaves the machine.
- **Tone** — casual, semi-casual, balanced, semi-formal, formal. A cleanup model
  rewrites the raw transcript in that tone.
- **Silence removal** — always on, using the 3 MB voice-detection model.
- **Vocabulary** — words, pronunciations ("Tauri" → "Towery, Tory app"),
  find-and-replace rules, CSV import/export, and optional auto-learning plus
  suggestions mined from local files and repos.
- **History** — browse, retry failed dictations, retention window, optional
  audio retention.
- **Audio** — microphone picker, sound effects, duck/pause/mute/muffle other
  playback (Muffle is a PipeWire filter plugin), recording indicator (pill or
  edge glow), keep-microphone-ready to stop clipped first words.
- **Shortcuts** — toggle (`Alt+Space`), hold-to-talk (e.g. `RightSuper`), cancel
  (`Escape`).
- **Surfaces** — GUI settings window (`superwhisper-settings`), tray/bar
  indicator (`superwhisper-indicator`), JSON CLI, `--tui` terminal interface,
  Quickshell panel for Omarchy, fcitx5 addon, GNOME extension.
- **Acceleration** — CPU, CUDA or Vulkan for both the ASR worker and the
  acoustic-vocabulary worker; `auto` picks the GPU.

## Layout

| Path | What it is |
|---|---|
| `bin/superwhisper` | 17 MB main daemon / CLI |
| `bin/superwhisper-settings` | 24 MB settings GUI |
| `bin/superwhisper-indicator` | 1 MB status indicator |
| `bin/asr-worker`, `-baseline` | speech recognition workers (Vulkan / CPU) |
| `bin/cleanup-worker`, `-baseline`, `-vulkan` | transcript cleanup workers |
| `bin/libsuperwhisper-vulkan-shaders.so` | precompiled Vulkan shaders (50 MB) |
| `lib/libonnxruntime.so*` | ONNX Runtime 1.24.2 |
| `lib/libsuperwhisper_muffle.so` | PipeWire muffle filter |
| `lib/fcitx5/` | fcitx5 input-method addon |
| `run.sh` | portable launcher (sets app dir, runtime dir, worker paths) |
| `scripts/` | Python helpers: doctor, updater, portal, paste, Omarchy panel |
| `templates/qwen3.jinja` | chat template for the cleanup model |
| `assets/` | icons, sounds, model catalog, language list, prompts, GNOME extension, Omarchy panel |
| `packaging/` | `/usr/bin/superwhisper` shim + systemd user unit (**not** part of `/opt/superwhisper`) |

## Running it

The install is portable: `XDG_RUNTIME_DIR` must be set and Vulkan drivers
present.

```bash
./run.sh doctor      # dependency check
./run.sh status      # readiness, workers, last dictation
./run.sh --help
```

Normally it runs as a user service instead:

```bash
systemctl --user enable --now superwhisper    # packaging/superwhisper.service
```

The unit execs `/usr/bin/superwhisper daemon`, which is the shim in
`packaging/bin-superwhisper` — it sets the Hyprland bindings path and execs
`/opt/superwhisper/run.sh "$@"`.

## Not in this repo

- **Offline models** — ~2.6 GB in `~/.local/share/superwhisper`. Download them
  from the app (`superwhisper models download cohere-transcription` etc.).
- **Config** — `~/.config/superwhisper` (preferences, shortcuts, vocabulary).
- **Licence state** — `license.json` is deliberately not copied.

## Notes for a better GUI

The daemon is already a clean backend, so a new front-end does not need any of
these binaries to be rebuilt:

- every CLI command prints JSON (`status`, `general show`, `models show`,
  `audio show`, `shortcuts show`, `vocab show`, `history list`, `license status`);
- the Quickshell panel talks to the daemon over a documented protocol —
  `assets/omarchy-plugin/superwhisper-panel/PROTOCOL.md`;
- `assets/omarchy-plugin/superwhisper-panel/` is a complete, MIT-licensed QML
  reference client (Panel.qml, Service.qml, Model.js, a Python status helper and
  a fake daemon for development).
