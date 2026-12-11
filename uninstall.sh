#!/usr/bin/env bash
set -euo pipefail

systemctl --user disable --now superwhisper.service >/dev/null 2>&1 || true
systemctl --user disable --now superwhisper-update.timer >/dev/null 2>&1 || true
# Stopping the service stopped Muffle's filter (superwhisper-muffle.service, a
# transient unit, whose ExecStop moves its streams to the output first). This
# stops one a daemon outside the service left running.
systemctl --user stop superwhisper-muffle.service >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/superwhisper.service" \
  "$HOME/.config/systemd/user/superwhisper-update.service" \
  "$HOME/.config/systemd/user/superwhisper-update.timer"
systemctl --user daemon-reload

# fcitx5 stops loading the addon at its next start.
rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/fcitx5/addon/superwhisper.conf"

# On Plasma, Superwhisper's offer may have made fcitx5 the input method
# (text-commit-offer says so). Put that back to none, as it was before, and
# forget the answer so a reinstall can offer it again. An input method the
# user chose themselves is left alone.
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/superwhisper"
if [[ "$(cat "$config_dir/text-commit-offer" 2>/dev/null)" == enabled ]] && command -v kwriteconfig6 >/dev/null \
  && [[ "$(kreadconfig6 --file kwinrc --group Wayland --key InputMethod 2>/dev/null)" == */org.fcitx.Fcitx5.desktop ]]; then
  kwriteconfig6 --file kwinrc --group Wayland --key InputMethod --notify --delete || true
  rm -f "$config_dir/text-commit-offer"
fi

# Shortcuts registered through the desktop's portal stay reserved after the
# app is gone; on Plasma, release them (the service is stopped, so they are
# inactive and cleanUp removes them).
# The app ID's component, and the old name's from before it.
for component in com_superwhisper_Superwhisper superwhisper; do
  busctl --user call org.kde.kglobalaccel "/component/$component" org.kde.kglobalaccel.Component cleanUp \
    >/dev/null 2>&1 || true
done

# GNOME (48 and 49) keeps the keys the user approved in dconf, under the app ID.
if command -v dconf >/dev/null; then
  dconf reset -f /org/gnome/settings-daemon/global-shortcuts/com.superwhisper.Superwhisper/ >/dev/null 2>&1 || true
  apps="$(dconf read /org/gnome/settings-daemon/global-shortcuts/applications 2>/dev/null || true)"
  if [[ "$apps" == *com.superwhisper.Superwhisper* ]]; then
    rest="$(python3 -c 'import ast,sys; print([a for a in ast.literal_eval(sys.argv[1].removeprefix("@as ")) if a != "com.superwhisper.Superwhisper"])' "$apps" 2>/dev/null || true)"
    if [[ -z "$rest" || "$rest" == "[]" ]]; then
      dconf reset /org/gnome/settings-daemon/global-shortcuts/applications >/dev/null 2>&1 || true
    else
      dconf write /org/gnome/settings-daemon/global-shortcuts/applications "$rest" >/dev/null 2>&1 || true
    fi
  fi
fi
# What was bound is derived from settings and the desktop; settings stay.
rm -f "$config_dir/shortcuts.active.json"

bindings="$HOME/.config/hypr/bindings.lua"
if [[ -f "$bindings" ]]; then
  python3 - "$bindings" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1]); text=p.read_text()
begin='-- Superwhisper managed shortcuts BEGIN'; end='-- Superwhisper managed shortcuts END'
if begin in text:
    a=text.index(begin); b=text.index(end,a)+len(end)
    p.write_text((text[:a]+text[b:]).rstrip()+'\n')
PY
  hyprctl reload >/dev/null 2>&1 || true
fi

# niri: the marked include line in config.kdl (and the comment written above
# it), then the binds file. niri reloads on the change.
niri_config="${NIRI_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/niri/config.kdl}"
if [[ -f "$niri_config" && ! -L "$niri_config" ]]; then
  python3 - "$niri_config" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1]); text = p.read_text()
mark = '// superwhisper: managed shortcuts'
kept = []
for line in text.splitlines():
    if line.rstrip().endswith(mark):
        if kept and kept[-1].startswith("// Superwhisper's dictation shortcuts"):
            kept.pop()
        if kept and not kept[-1].strip():
            kept.pop()
        continue
    kept.append(line)
new = '\n'.join(kept) + ('\n' if text.endswith('\n') else '')
if new != text:
    p.write_text(new)
PY
fi
rm -f "$(dirname -- "$niri_config")/superwhisper.kdl"

# The second name is what beta 6 installed, before the id was namespaced.
for plugin in superwhisper-panel superwhisper; do
  if [[ -L "$HOME/.config/omarchy/plugins/$plugin" ]]; then
    omarchy plugin disable "${plugin/-panel/.panel}" >/dev/null 2>&1 || true
    rm -f "$HOME/.config/omarchy/plugins/$plugin"
    omarchy-shell -q shell rescanPlugins || true
  fi
done
# Puts Omarchy's Dictation indicator back, unless the user has changed that widget since.
python3 "${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app/current/scripts/omarchy-dictation-indicator.py" --remove 2>/dev/null || true
# Leaves every other key in the file untouched, and deletes a file that held only ours.
menu="$HOME/.config/omarchy/extensions/omarchy-menu.jsonc"
app="${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app"
if [[ -d "$app" && -f "$menu" ]]; then
  python3 "$app/current/scripts/omarchy-menu-rows.py" --remove 2>/dev/null ||
    echo "Could not update $menu; Superwhisper's rows may still be in it." >&2
  rmdir -- "$HOME/.config/omarchy/extensions" 2>/dev/null || true
fi

# Hand dictation back rather than leaving the bar pointed at a provider that is
# about to be gone. omarchy-dictation falls back on its own, but the stale
# preference would reclaim the slot if Superwhisper were ever reinstalled.
if [[ "$(cat "$HOME/.config/omarchy/defaults/dictation" 2>/dev/null)" == "superwhisper" ]]; then
  rm -f "$HOME/.config/omarchy/defaults/dictation"
fi

# Our GNOME custom keybindings (Ubuntu 24.04 and other GNOME before 48); no other entries.
python3 "${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app/current/scripts/gnome_keys.py" remove 2>/dev/null || true

gnome_link="${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/superwhisper@superwhisper.com"
if [[ -L "$gnome_link" ]]; then
  gnome-extensions disable superwhisper@superwhisper.com >/dev/null 2>&1 \
    || python3 "${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app/current/scripts/gnome_extension.py" disable 2>/dev/null || true
  rm -f "$gnome_link"
fi

for skills in "$HOME/.agents/skills" "$HOME/.claude/skills" "$HOME/.codex/skills" "$HOME/.pi/agent/skills"; do
  if [[ -L "$skills/superwhisper" ]]; then rm -f "$skills/superwhisper"; fi
done
# The service links Superwhisper's WirePlumber suspend hook when the
# keepMicrophoneReady setting asks for it; WirePlumber uses its stock hook again
# from its next start.
for link in "${XDG_CONFIG_HOME:-$HOME/.config}/wireplumber/wireplumber.conf.d/superwhisper-keep-inputs-ready.conf" \
    "${XDG_DATA_HOME:-$HOME/.local/share}/wireplumber/scripts/superwhisper"; do
  if [[ -L "$link" ]]; then rm -f "$link"; fi
done

# Undo what automatic vocabulary changed for accessibility, as listed when it
# was turned on (someone who had accessibility on already keeps it); its
# environment file is Superwhisper's own, by its header. An item that cannot
# be undone now stays listed, so running this again retries it.
sw_config="${SUPERWHISPER_CONFIG_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/superwhisper}"
accessibility_changes="$sw_config/accessibility-changes"
if [[ -f "$accessibility_changes" && ! -r "$accessibility_changes" ]]; then
  echo "Could not read $accessibility_changes; accessibility settings Superwhisper turned on were left as they are." >&2
elif [[ -f "$accessibility_changes" ]]; then
  left=()
  while IFS= read -r item || [[ -n "$item" ]]; do
    case "$item" in
      # A screen reader turned on since needs it: left on, and no longer ours.
      toolkit-accessibility)
        if [[ "$(gsettings get org.gnome.desktop.a11y.applications screen-reader-enabled 2>/dev/null)" == true ]]; then
          echo "Left GNOME's toolkit accessibility on, as a screen reader is on." >&2
        else
          gsettings set org.gnome.desktop.interface toolkit-accessibility false 2>/dev/null || left+=("$item")
        fi ;;
      environment)
        systemctl --user unset-environment NO_AT_BRIDGE QT_ACCESSIBILITY QT_LINUX_ACCESSIBILITY_ALWAYS_ON 2>/dev/null ||
          left+=("$item") ;;
      "flag "*)
        flags=${item#flag }
        if [[ -f "$flags" && ! -r "$flags" ]]; then
          left+=("$item")
        elif [[ -f "$flags" ]] && grep -qx -- '--force-renderer-accessibility' "$flags"; then
          kept=$(grep -vx -- '--force-renderer-accessibility' "$flags" || true)
          { if [[ -n "$kept" ]]; then printf '%s\n' "$kept"; fi; } 2>/dev/null > "$flags" || left+=("$item")
        fi ;;
    esac
  done < "$accessibility_changes"
  if (( ${#left[@]} )); then
    echo "Could not undo these accessibility changes; run uninstall.sh again to retry:" >&2
    printf '  %s\n' "${left[@]}" >&2
    printf '%s\n' "${left[@]}" 2>/dev/null > "$accessibility_changes" || true
  else
    rm -f "$accessibility_changes" 2>/dev/null || echo "Could not remove $accessibility_changes" >&2
  fi
fi
accessibility_env="${XDG_CONFIG_HOME:-$HOME/.config}/environment.d/90-superwhisper-accessibility.conf"
if [[ -f "$accessibility_env" ]] &&
   [[ "$(head -n 1 "$accessibility_env" 2>/dev/null)" == "# Managed by Superwhisper for AT-SPI correction capture." ]]; then
  rm -f "$accessibility_env" 2>/dev/null || echo "Could not remove $accessibility_env" >&2
fi

# Only the installer's own files, by their first line.
for path_file in "${XDG_CONFIG_HOME:-$HOME/.config}/environment.d/60-superwhisper-path.conf" \
  "${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/superwhisper.fish"; do
  if [[ -f "$path_file" ]] &&
     [[ "$(head -n 1 "$path_file" 2>/dev/null)" == "# Superwhisper: superwhisper on PATH" ]]; then
    rm -f "$path_file" 2>/dev/null || echo "Could not remove $path_file" >&2
  fi
done
# The installer's marked block: only a begin marker followed by its end
# marker, and anything after an unmatched begin is put back. The result is
# built in a temporary file and copied back over the startup file (through a
# symlink: stow, yadm) only when a block was removed, so the file keeps its
# owner, mode, ACLs and links, and one Superwhisper cannot write is left alone.
path_begin="# >>> Superwhisper: superwhisper on PATH >>>"
path_end="# <<< Superwhisper: superwhisper on PATH <<<"
path_tmp=""
trap 'rm -f "${path_tmp:-}"' EXIT
for rc in "$HOME/.bashrc" "${ZDOTDIR:-$HOME}/.zshrc"; do
  [[ -f "$rc" ]] || continue
  if [[ ! -r "$rc" ]]; then
    echo "Could not read $rc; remove any lines from \"$path_begin\" to \"$path_end\" yourself." >&2
    continue
  fi
  grep -qxF "$path_begin" "$rc" || continue
  target=$(readlink -f -- "$rc") || continue
  path_tmp=$(mktemp) || continue
  # Exit 3: no complete block, nothing to change.
  status=0
  awk -v b="$path_begin" -v e="$path_end" '
    $0 == b { for (i = 1; i <= n; i++) print held[i]; n = 0; held[++n] = $0; next }
    n { held[++n] = $0; if ($0 == e) { n = 0; removed = 1 } next }
    { print }
    END { for (i = 1; i <= n; i++) print held[i]; exit removed ? 0 : 3 }' "$target" > "$path_tmp" || status=$?
  if [[ "$status" == 0 ]]; then
    cat "$path_tmp" 2>/dev/null > "$target" || echo "Could not remove Superwhisper's PATH lines from $rc" >&2
  elif [[ "$status" != 3 ]]; then
    echo "Could not remove Superwhisper's PATH lines from $rc" >&2
  fi
  rm -f "$path_tmp"
  path_tmp=""
done
rm -f "$HOME/.local/bin/superwhisper" "$HOME/.local/share/applications/superwhisper.desktop" "$HOME/.local/share/applications/com.superwhisper.Superwhisper.desktop" "${XDG_DATA_HOME:-$HOME/.local/share}/applications/superwhisper-url.desktop"
# Keep files added to the same directories and replacements for our assets.
asset_matches() {
  local installed packaged
  [[ -f "$1" && ! -L "$1" && -f "$2" ]] || return 1
  installed=$(sha256sum < "$1") || return 1
  packaged=$(sha256sum < "$2") || return 1
  [[ "$installed" == "$packaged" ]]
}
assets="${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app/current/assets"
font_dir="$HOME/.local/share/fonts/superwhisper"
font="$font_dir/SuperwhisperTUI.ttf"
if [[ ! -L "$font_dir" ]] && asset_matches "$font" "$assets/linux-status/SuperwhisperTUI.ttf"; then
  if rm -f "$font" 2>/dev/null; then
    rmdir "$font_dir" 2>/dev/null || true
    command -v fc-cache >/dev/null && fc-cache -f >/dev/null 2>&1 || true
  else
    echo "Could not remove $font." >&2
  fi
fi
icon_theme="$HOME/.local/share/icons/hicolor"
icons_removed=false
# Bundled icons are named by pixel size: assets/app-icon/256.png
for source in "$assets"/app-icon/*.png; do
  size=$(basename "$source" .png)
  [[ "$size" =~ ^[0-9]+$ ]] || continue
  icon="$icon_theme/${size}x${size}/apps/superwhisper.png"
  if asset_matches "$icon" "$source"; then
    if rm -f "$icon" 2>/dev/null; then
      icons_removed=true
    else
      echo "Could not remove $icon." >&2
    fi
  fi
  # Once empty, as with the font folder; one holding another icon stays.
  rmdir -- "$icon_theme/${size}x${size}/apps" "$icon_theme/${size}x${size}" 2>/dev/null || true
done
if $icons_removed && command -v gtk-update-icon-cache >/dev/null; then
  gtk-update-icon-cache -f -t "$icon_theme" >/dev/null 2>&1 || true
fi

# Snapshot name, from register-deeplinks.py: mimeapps.list.superwhisper-backup-1764201600123456789
# Drop only snapshots the live file already holds, with or without our deep-link default.
mime="${config_dir%/superwhisper}/mimeapps.list"
deeplink="x-scheme-handler/superwhisper=superwhisper-url.desktop"
nanosecond_stamp='^[0-9]{19}$'
if [[ -f "$mime" ]]; then
  if live=$(sha256sum 2>/dev/null < "$mime") &&
     without_deeplink=$({ grep -vxF -e "$deeplink" -e "$deeplink;" "$mime" 2>/dev/null || [[ $? == 1 ]]; } | sha256sum); then
    for snapshot in "$mime".superwhisper-backup-*; do
      [[ "${snapshot#"$mime".superwhisper-backup-}" =~ $nanosecond_stamp ]] || continue
      [[ -f "$snapshot" && ! -L "$snapshot" ]] || continue
      saved=$(sha256sum < "$snapshot") || continue
      if [[ "$saved" == "$live" || "$saved" == "$without_deeplink" ]]; then
        rm -f "$snapshot" 2>/dev/null || echo "Could not remove $snapshot." >&2
      fi
    done
  else
    echo "Could not read $mime; kept the MIME backups." >&2
  fi
fi

# Windows and helpers still running from this install (settings, the status
# server), not this script or what started it.
app_root="${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app/"
for pid in $(pgrep -u "$(id -u)" -f -- "$app_root" || true); do
  [[ "$pid" == "$$" || "$pid" == "$PPID" ]] || kill "$pid" 2>/dev/null || true
done
# Sockets and directories the running app left in the runtime directory.
if [[ -n "${XDG_RUNTIME_DIR:-}" ]]; then
  rm -rf "$XDG_RUNTIME_DIR/superwhisper" "$XDG_RUNTIME_DIR/superwhisper-settings.sock" "$XDG_RUNTIME_DIR"/superwhisper-tray-* \
    "$XDG_RUNTIME_DIR/superwhisper-panel-pycache"
fi
rm -rf "${XDG_DATA_HOME:-$HOME/.local/share}/superwhisper/app"
echo "Removed the Superwhisper application. Preferences, history and downloaded models were retained."
