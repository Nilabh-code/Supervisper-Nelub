#!/usr/bin/env bash
# Supervisper launcher — macOS app bundle entry point.
# MIT licensed. Superwhisper itself is NOT bundled; this only finds and opens it.

set -u

APP="/Applications/Superwhisper.app"
DOWNLOAD_URL="https://superwhisper.com/download"

find_cli() {
  local c
  if [ -n "${SUPERVISPER_CLI:-}" ] && [ -x "${SUPERVISPER_CLI}" ]; then
    printf '%s\n' "$SUPERVISPER_CLI"; return 0
  fi
  for c in \
    "$APP/Contents/MacOS/superwhisper" \
    "$APP/Contents/Resources/superwhisper" \
    "$HOME/.local/bin/superwhisper" \
    /usr/local/bin/superwhisper \
    /opt/homebrew/bin/superwhisper; do
    if [ -x "$c" ]; then printf '%s\n' "$c"; return 0; fi
  done
  command -v superwhisper 2>/dev/null || return 1
}

CLI="$(find_cli || true)"

case "${1:-}" in
  --status|status)
    if [ -z "$CLI" ]; then
      printf '{"installed": false}\n'
      exit 1
    fi
    exec "$CLI" status
    ;;
  --version|-v)
    printf 'Supervisper 0.2.0\n'
    exit 0
    ;;
  --help|-h)
    cat <<'EOF'
Supervisper 0.2.0 — launcher for Superwhisper dictation (macOS)

  Supervisper             open the Superwhisper window
  Supervisper --status    print the daemon status JSON
  Supervisper --version   print this launcher's version

Supervisper is a front-end. Superwhisper must be installed separately:
https://superwhisper.com/download
EOF
    exit 0
    ;;
esac

if [ -d "$APP" ]; then
  open -a "$APP" 2>/dev/null || open "$APP" 2>/dev/null || true
  exit 0
fi

if command -v osascript >/dev/null 2>&1; then
  answer="$(osascript -e 'display dialog "Supervisper needs Superwhisper, which is not installed.\n\nDownload it from superwhisper.com, then reopen Supervisper." buttons {"Cancel", "Open download page"} default button "Open download page" with title "Supervisper"' 2>/dev/null || true)"
  case "$answer" in
    *"Open download page"*) open "$DOWNLOAD_URL" ;;
  esac
else
  open "$DOWNLOAD_URL"
fi

echo "Supervisper: Superwhisper is not installed. Get it from $DOWNLOAD_URL" >&2
exit 1
