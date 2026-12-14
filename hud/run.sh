#!/usr/bin/env bash
# Run the Supervisper HUD as a standalone Quickshell overlay.
#   ./hud/run.sh            real microphone, follows Superwhisper's recording phase
#   ./hud/run.sh --demo     synthetic data, for screenshots
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname -- "$here")"

if [ ! -x "$root/sense/.venv/bin/sense" ]; then
  echo "sense is not set up: cd sense && uv venv && uv pip install -e ." >&2
  exit 1
fi

export SENSE_BIN="$root/sense/.venv/bin/sense"
if [ "${1:-}" = "--demo" ]; then
  export SENSE_ARGS="--demo"
  shift
fi

exec qs -p "$here" "$@"
