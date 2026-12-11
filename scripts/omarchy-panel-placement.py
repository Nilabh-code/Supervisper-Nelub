#!/usr/bin/env python3
"""Print the `omarchy plugin enable` flags that put the widget before the clock, else after the tray."""
import json, sys
layout = {}
# {"bar": {"layout": {"center": [{"id": "omarchy.clock"}], "right": ["omarchy.tray", {"id": "omarchy.battery"}]}}}
for path in sys.argv[1:]:
    try:
        with open(path) as f:
            candidate = json.load(f)["bar"]["layout"]
    except (OSError, ValueError, KeyError, TypeError):
        continue
    if isinstance(candidate, dict):
        layout = candidate
        break
def ids(section):
    return [e.get("id") if isinstance(e, dict) else e for e in layout.get(section) or []]
if any("omarchy.clock" in ids(section) for section in layout):
    print("--before omarchy.clock")
else:
    tray = next((i for i in ids("right") if i == "omarchy.tray" or str(i).endswith(".tray")), None)
    print("--section right" + (f" --after {tray}" if tray else ""))
