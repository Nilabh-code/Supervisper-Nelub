#!/usr/bin/env python3
"""Let the Superwhisper panel take over from Omarchy's Dictation indicator.

Omarchy's `omarchy.indicators` bar widget carries a Dictation item that is wired
to voxtype: it reads `omarchy-voxtype-status`, and a click runs
`omarchy-voxtype-config`, which offers to install voxtype. With the Superwhisper
panel in the bar that item is a second, dead dictation control. Hovering the
center of the bar shows "Dictate", and clicking it offers a different product.
So once the panel is in the bar, this hides that one item through the widget's
own `items` setting. It goes through the shell's setBarWidget, the IPC behind
`omarchy bar set`, and leaves every other indicator showing.

It acts once. The first run that finds the panel in the bar records what each
indicators widget showed before; later runs, including every update, do nothing,
so a user who puts Dictation back keeps it. `--remove` (the uninstaller) restores
what was recorded, but only on a widget whose items are still the ones this set.
A user who has changed them since owns them.

The options come from Omarchy's own manifest for the widget, not a copy kept
here, so an indicator Omarchy adds later is not hidden by an old list.

This holds on an Omarchy that routes dictation through `omarchy-dictation`
too. There the item would follow Superwhisper, but the widget beside the clock
already is Superwhisper's dictation control, and the item lighting up next to
it on every recording would be a second one.

Usage: omarchy-dictation-indicator.py --install | --remove
         [--shell-json PATH] [--manifest PATH] [--state PATH]
"""
import json
import os
import subprocess
import sys

WIDGET = "omarchy.indicators"
HIDDEN = "Dictation"
PANEL = "superwhisper.panel"


def entry_id(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and entry.get("id"):
        return str(entry["id"])
    return ""


def load_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def layout_of(shell):
    layout = (shell or {}).get("bar", {}).get("layout") if isinstance(shell, dict) else None
    return layout if isinstance(layout, dict) else {}


def chosen_items(entry):
    """What the widget was told to show, or None for Omarchy's default (all)."""
    for key in ("items", "indicators"):  # Indicators.qml reads both, items first
        value = entry.get(key) if isinstance(entry, dict) else None
        if isinstance(value, list) and value:
            return value
    return None


def defaults_from(manifest):
    for field in (manifest or {}).get("barWidget", {}).get("schema", []):
        if isinstance(field, dict) and field.get("key") == "items":
            return [o["value"] for o in field.get("options", []) if isinstance(o, dict) and o.get("value")]
    return []


def bar_set(section, index, items):
    # The shell's setBarWidget, which `omarchy bar set` wraps. Not the wrapper
    # itself: `qs ipc call` splits an argument that starts with "[" into a list,
    # so `omarchy bar set … '[…]' --json` reaches the shell with too many
    # arguments and can never set an array. JSON.parse skips the leading space.
    # The shell answers "ok", or an error on stdout with exit 0.
    selector = json.dumps({"section": section, "index": index})
    try:
        result = subprocess.run(
            ["omarchy-shell", "shell", "setBarWidget", WIDGET, "items",
             " " + json.dumps(items), selector],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and result.stdout.strip() == "ok"


def write_state(path, instances):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temporary = f"{path}.{os.getpid()}"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({"instances": instances}, handle, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def install(shell_json, manifest_path, state):
    if os.path.exists(state):
        return 0  # already done once; what the bar shows now is the user's
    layout = layout_of(load_json(shell_json))
    if not any(entry_id(e) == PANEL for section in layout.values()
               if isinstance(section, list) for e in section):
        return 0  # nothing has taken over yet; a later run will see the panel
    defaults = defaults_from(load_json(manifest_path))
    if HIDDEN not in defaults:
        return 0  # an Omarchy without that item, or a manifest this cannot read

    done, failed = [], False
    for section, entries in layout.items():
        if not isinstance(entries, list):
            continue
        for index, entry in enumerate(entries):
            if entry_id(entry) != WIDGET:
                continue
            before = chosen_items(entry)
            showing = before if before is not None else defaults
            if HIDDEN not in [entry_id(item) for item in showing]:
                continue
            after = [item for item in showing if entry_id(item) != HIDDEN]
            if not after:
                continue  # an instance kept only for Dictation is a deliberate choice
            if bar_set(section, index, after):
                done.append({"section": section, "index": index, "before": before, "after": after})
            else:
                failed = True
    # No shell to ask (an update from a TTY): leave no record, so the next run tries again.
    if failed and not done:
        return 0
    write_state(state, done)
    return 0


def remove(shell_json, state):
    record = load_json(state)
    if record is None:
        return 0
    layout = layout_of(load_json(shell_json))
    for instance in record.get("instances", []):
        entries = layout.get(instance.get("section"))
        index = instance.get("index")
        if not isinstance(entries, list) or not isinstance(index, int) or index >= len(entries):
            continue
        entry = entries[index]
        if entry_id(entry) != WIDGET or chosen_items(entry) != instance.get("after"):
            continue
        # An empty list is the widget's own "show everything", which is what no
        # setting meant before.
        bar_set(instance["section"], index, instance.get("before") or [])
    try:
        os.remove(state)
    except OSError:
        pass
    return 0


def main(argv):
    def option(name, default):
        return argv[argv.index(name) + 1] if name in argv else default

    omarchy = os.environ.get("OMARCHY_PATH", "/usr/share/omarchy")
    shell_json = option("--shell-json", os.path.expanduser("~/.config/omarchy/shell.json"))
    manifest = option("--manifest", f"{omarchy}/shell/plugins/bar/widgets/Indicators.manifest.json")
    state_home = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    state = option("--state", f"{state_home}/superwhisper/omarchy-dictation-indicator.json")
    if "--remove" in argv:
        return remove(shell_json, state)
    return install(shell_json, manifest, state)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
