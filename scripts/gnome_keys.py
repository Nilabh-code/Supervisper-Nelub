#!/usr/bin/env python3
"""Superwhisper's shortcuts as GNOME custom keybindings.

GNOME before 48 has no GlobalShortcuts portal. Its settings daemon runs a
command for a key, so toggle and cancel are added as two keybindings of our
own (fixed paths below) that run `superwhisper record` and `cancel`. Entries
of the user's are never touched. They see key-down only: push to talk goes
through the Shell extension (see hold()).

Usage: gnome_keys.py remove
"""
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

SCHEMA = 'org.gnome.settings-daemon.plugins.media-keys'
ITEM = SCHEMA + '.custom-keybinding'
BASE = '/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/'
OURS = {'toggle': BASE + 'superwhisper-toggle/', 'cancel': BASE + 'superwhisper-cancel/'}
NAMES = {'toggle': 'Superwhisper: start or stop dictation', 'cancel': 'Superwhisper: cancel dictation'}
VERBS = {'toggle': 'record', 'cancel': 'cancel'}
MODIFIERS = {'CTRL': '<Control>', 'ALT': '<Alt>', 'SHIFT': '<Shift>', 'LOGO': '<Super>'}

# Clutter's modifier bits, as the extension polls them.
MASKS = {'SHIFT': 1, 'CTRL': 4, 'ALT': 8, 'LOGO': 1 << 26}


def accelerator(trigger):
    """A portal trigger ("CTRL+SHIFT+Escape") as GNOME's ("<Control><Shift>Escape"), or None."""
    *modifiers, key = trigger.split('+')
    if not key or any(part not in MODIFIERS for part in modifiers):
        return None
    return ''.join(MODIFIERS[part] for part in dict.fromkeys(modifiers)) + key


def hold(trigger):
    """Push to talk's (accelerator, modifier mask) for the extension, or (None, reason).
    A bare function key is held by the extension's keyboard grab, no other bare key."""
    accel = accelerator(trigger)
    if not accel:
        return None, f'{trigger} is not a key GNOME can grab'
    modifiers = set(trigger.split('+')[:-1])
    if not modifiers and not re.fullmatch(r'F([1-9]|1[0-9]|2[0-4])', accel):
        return None, 'push to talk on GNOME needs a modifier with its key'
    return (accel, sum(MASKS[m] for m in modifiers)), None


def merged(current, wanted):
    """The keybinding list with exactly our wanted paths: the user's entries
    stay as they are, in order; ours not wanted leave."""
    kept = [path for path in current if path not in OURS.values() or path in wanted]
    return kept + [path for path in wanted if path not in kept]


def launcher():
    """The installed launcher's absolute path: the settings daemon's PATH lacks ~/.local/bin."""
    home = Path.home() / '.local/bin/superwhisper'
    return str(home) if os.access(home, os.X_OK) else shutil.which('superwhisper')


class Store:
    """GSettings, through Gio; tests pass a stand-in with the same two methods."""

    def __init__(self):
        from gi.repository import Gio
        self.Gio = Gio

    def available(self):
        source = self.Gio.SettingsSchemaSource.get_default()
        return bool(source and source.lookup(SCHEMA, True) and source.lookup(ITEM, True))

    def root(self):
        return self.Gio.Settings.new(SCHEMA)

    def item(self, path):
        return self.Gio.Settings.new_with_path(ITEM, path)

    def sync(self):
        self.Gio.Settings.sync()


def sync(wanted, command, store, paused=False):
    """Make our entries match wanted ({id: portal trigger}); paused clears the
    keys but keeps the entries. Returns {id: GNOME accelerator} for each."""
    root = store.root()
    current = list(root.get_strv('custom-keybindings'))
    accelerators = {}
    for shortcut, trigger in wanted.items():
        accel = accelerator(trigger) if shortcut in OURS else None
        if accel:
            accelerators[shortcut] = accel
    # Entries are complete before they are listed.
    for shortcut, accel in accelerators.items():
        item = store.item(OURS[shortcut])
        for key, value in (('name', NAMES[shortcut]), ('command', f'{shlex.quote(command)} {VERBS[shortcut]}'),
                           ('binding', '' if paused else accel)):
            if item.get_string(key) != value:
                item.set_string(key, value)
    updated = merged(current, [OURS[shortcut] for shortcut in accelerators])
    if updated != current:
        root.set_strv('custom-keybindings', updated)
    for shortcut, path in OURS.items():
        if shortcut not in accelerators:
            item = store.item(path)
            for key in ('name', 'command', 'binding'):
                item.reset(key)
    store.sync()
    return accelerators


def remove(store):
    sync({}, '', store)


def main():
    if sys.argv[1:] != ['remove']:
        print(__doc__)
        return 2
    try:
        store = Store()
        if not store.available():
            return 0
        remove(store)
    except (ImportError, ValueError):
        pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
