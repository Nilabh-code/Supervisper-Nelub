#!/usr/bin/env bash
# Build the macOS .app and .dmg on Linux.
#
# Needs three small host tools (none of them from macOS):
#   mkfs.hfsplus   hfsprogs
#   hfsplus        planetbeing/libdmg-hfsplus  (build/hfs/hfsplus)
#   dmg            fanquake/libdmg-hfsplus     (build/dmg/dmg)
# Point to them with MKFS_HFSPLUS / HFSPLUS / DMG_TOOL if they are not on PATH.
#
# The bundle is unsigned: the first launch needs right-click -> Open (Gatekeeper),
# or `xattr -dr com.apple.quarantine /Applications/Supervisper.app`.
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$(dirname -- "$here")"
version="${VERSION:-0.1.0}"
out="$root/dist"
app="$out/Supervisper.app"
stage="$out/dmg-stage"
img="$out/Supervisper-${version}.img"
dmg_out="$out/Supervisper-${version}.dmg"

mkfs_cmd="${MKFS_HFSPLUS:-mkfs.hfsplus}"
hfs_cmd="${HFSPLUS:-hfsplus}"
dmg_cmd="${DMG_TOOL:-dmg}"

for t in "$mkfs_cmd" "$hfs_cmd" "$dmg_cmd" convert python3; do
  command -v "$t" >/dev/null 2>&1 || { echo "missing tool: $t" >&2; exit 1; }
done

rm -rf "$app" "$stage" "$img" "$dmg_out"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$stage"

install -m 0755 "$here/macos/launcher.sh" "$app/Contents/MacOS/Supervisper"
install -m 0644 "$here/macos/Info.plist" "$app/Contents/Info.plist"
printf 'APPL????' > "$app/Contents/PkgInfo"

convert -background none -density 384 "$here/icon.svg" -resize 1024x1024 "$out/icon-1024.png"
python3 "$here/make-icns.py" "$out/icon-1024.png" "$app/Contents/Resources/appicon.icns"

cp -a "$app" "$stage/"

truncate -s 16M "$img"
"$mkfs_cmd" -v "Supervisper" "$img" >/dev/null
"$hfs_cmd" "$img" addall "$stage" >/dev/null
"$hfs_cmd" "$img" chmod 0755 /Supervisper.app/Contents/MacOS/Supervisper >/dev/null
"$hfs_cmd" "$img" chmod 0755 /Supervisper.app/Contents/MacOS >/dev/null
"$hfs_cmd" "$img" chmod 0755 /Supervisper.app/Contents >/dev/null
"$hfs_cmd" "$img" chmod 0755 /Supervisper.app >/dev/null

"$dmg_cmd" "$img" "$dmg_out" >/dev/null

echo
echo "built: $dmg_out"
ls -lh "$dmg_out"
