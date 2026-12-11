#!/usr/bin/env python3
"""Rename the bar widget's beta 6 id "superwhisper" to "superwhisper.panel" in shell.json, in place; print "placed" when the widget is in the bar."""
import json, os, shutil, sys, tempfile
path = sys.argv[1]
try:
    with open(path) as f:
        shell = json.load(f)
except (OSError, ValueError):
    sys.exit(0)
OLD, NEW = "superwhisper", "superwhisper.panel"
bar = shell.get("bar") if isinstance(shell, dict) else None
layout = bar.get("layout") if isinstance(bar, dict) else None
if not isinstance(layout, dict):
    sys.exit(0)
def entry_id(entry):
    return entry.get("id") if isinstance(entry, dict) else entry
# {"bar": {"layout": {"right": [{"id": "omarchy.tray", "pinned": ["superwhisper"]}, {"id": "superwhisper", "size": 14}]}}}
# Only section entries are widgets: the tray's "superwhisper" in pinned or hidden is this app's tray item.
sections = [section for section in layout.values() if isinstance(section, list)]
placed = any(entry_id(entry) == NEW for section in sections for entry in section)
changed = False
for section in sections:
    kept = []
    for entry in section:
        if entry_id(entry) == OLD:
            changed = True
            if placed:
                continue
            entry = {**entry, "id": NEW} if isinstance(entry, dict) else NEW
            placed = True
        # An earlier installer renamed the tray item's pin too; no tray item is called superwhisper.panel.
        pinned = entry.get("pinned") if isinstance(entry, dict) else None
        if isinstance(pinned, list) and NEW in pinned:
            if OLD in pinned:
                entry["pinned"] = [name for name in pinned if name != NEW]
            else:
                entry["pinned"] = [OLD if name == NEW else name for name in pinned]
            changed = True
        kept.append(entry)
    section[:] = kept
if changed:
    shutil.copy2(path, path + ".bak.superwhisper-panel-rename")
    # Beside the file, so the one os.replace below swaps it whole.
    directory = os.path.dirname(path) or "."
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as out:
            temporary = out.name
            json.dump(shell, out, indent=2)
            out.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.remove(temporary)
# After the write, so a failed rewrite never reports a widget the file does not hold.
if placed:
    print("placed")
