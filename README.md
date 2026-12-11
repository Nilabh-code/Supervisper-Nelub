# Supervisper-Nelub

A snapshot of the **Superwhisper** install on this PC, taken 2026-12-11.

It is a straight copy of `/opt/superwhisper` — 110 files, 198 MB — plus the two
small files outside that folder which launch and supervise it (`packaging/`).
Nothing was modified apart from adding this README, `NOTICE.md`, `.gitattributes`
and `SHA256SUMS`.

> **This is not my software.** Superwhisper is a commercial dictation product by
> GoodAfternoon (superwhisper.com). The binaries here are proprietary and are
> included only as a personal backup of a licensed install. The one open-source
> piece is the Omarchy bar panel, MIT licensed — see `NOTICE.md`.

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
