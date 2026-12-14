#!/usr/bin/env bash
# Build the Linux AppImage. Requires: appimagetool (+ mksquashfs), ImageMagick,
# and a frozen `sense` binary (built here with PyInstaller if missing).
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname -- "$here")"
version="${VERSION:-0.2.0}"
out="$root/dist"
appdir="$out/Supervisper.AppDir"
tool="${APPIMAGETOOL:-appimagetool}"
libdir="$appdir/usr/lib/supervisper"

[ -x "$tool" ] || command -v "$tool" >/dev/null || {
  echo "appimagetool not found; set APPIMAGETOOL=/path/to/appimagetool" >&2
  exit 1
}

sense_bin="${SENSE_BIN:-$root/sense/build/dist/sense}"
if [ ! -x "$sense_bin" ]; then
  echo "==> freezing sense with PyInstaller"
  ( cd "$root/sense" \
    && uv pip install -q --python .venv/bin/python pyinstaller \
    && .venv/bin/pyinstaller --noconfirm --onefile --name sense \
         --distpath build/dist --workpath "${TMPDIR:-/tmp}/sense-pyi" \
         --specpath "${TMPDIR:-/tmp}" entry.py )
  sense_bin="$root/sense/build/dist/sense"
fi
[ -x "$sense_bin" ] || { echo "sense binary missing: $sense_bin" >&2; exit 1; }

rm -rf "$appdir"
mkdir -p "$out" \
  "$appdir/usr/share/applications" \
  "$appdir/usr/share/icons/hicolor/512x512/apps" \
  "$libdir/hud"

install -m 0755 "$here/linux/AppRun" "$appdir/AppRun"
install -m 0644 "$here/linux/supervisper.desktop" "$appdir/supervisper.desktop"
install -m 0755 "$sense_bin" "$libdir/sense"
install -m 0644 "$root/hud/shell.qml" "$libdir/hud/shell.qml"

convert -background none -density 384 "$here/icon.svg" -resize 512x512 "$appdir/supervisper.png"
cp "$appdir/supervisper.png" "$appdir/usr/share/icons/hicolor/512x512/apps/supervisper.png"
cp "$appdir/supervisper.desktop" "$appdir/usr/share/applications/supervisper.desktop"
ln -sf supervisper.png "$appdir/.DirIcon"

ARCH=x86_64 "$tool" --no-appstream "$appdir" "$out/Supervisper-${version}-x86_64.AppImage"

echo
echo "built: $out/Supervisper-${version}-x86_64.AppImage"
ls -lh "$out/Supervisper-${version}-x86_64.AppImage"
