#!/usr/bin/env python3
"""The Superwhisper GNOME Shell extension in the user's GNOME settings.

`enable` and `disable` edit org.gnome.shell's extension lists directly:
gnome-extensions only knows extensions the running shell has loaded, and on
Wayland a newly linked extension loads at the next login. `status` prints
JSON for doctor.py.

Usage: gnome_extension.py enable | disable | status
"""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

UUID = 'superwhisper@superwhisper.com'
OVERLAY_NAME = 'com.superwhisper.ShellOverlay'


def extensions_dir():
    data = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local/share')
    return Path(data) / 'gnome-shell/extensions'


def gnome_session():
    desktops = os.environ.get('XDG_CURRENT_DESKTOP', '').lower().split(':')
    return 'gnome' in desktops or bool(shutil.which('gnome-shell'))


def run(*args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read(key):
    """A gsettings string list, or None when org.gnome.shell is unavailable."""
    if not shutil.which('gsettings'):
        return None
    value = run('gsettings', 'get', 'org.gnome.shell', key)
    if value is None:
        return None
    value = value.removeprefix('@as ')
    try:
        items = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return None
    return [str(item) for item in items] if isinstance(items, list) else None


def write(key, items):
    return run('gsettings', 'set', 'org.gnome.shell', key, str(items)) is not None


def enable():
    enabled, disabled = read('enabled-extensions'), read('disabled-extensions')
    if enabled is None:
        return False
    ok = True
    if UUID not in enabled:
        ok = write('enabled-extensions', enabled + [UUID])
    if disabled and UUID in disabled:
        ok = write('disabled-extensions', [u for u in disabled if u != UUID]) and ok
    return ok


def disable():
    enabled = read('enabled-extensions')
    if enabled is None or UUID not in enabled:
        return enabled is not None
    return write('enabled-extensions', [u for u in enabled if u != UUID])


def status():
    installed = (extensions_dir() / UUID / 'metadata.json').is_file()
    enabled, disabled = read('enabled-extensions'), read('disabled-extensions')
    user_extensions_off = run('gsettings', 'get', 'org.gnome.shell', 'disable-user-extensions') == 'true'
    state = None
    if shutil.which('gnome-extensions'):
        info = run('gnome-extensions', 'info', UUID) or ''
        state = next((line.split(':', 1)[1].strip() for line in info.splitlines()
                      if line.strip().lower().startswith('state:')), None)
    return {
        'gnome': gnome_session(),
        'installed': installed,
        'enabled': (enabled is not None and UUID in enabled and UUID not in (disabled or [])
                    and not user_extensions_off),
        'userExtensionsDisabled': user_extensions_off,
        'state': state,
        # Its D-Bus name is on the bus only once the Shell has loaded it.
        'running': OVERLAY_NAME in (run('busctl', '--user', '--no-legend', 'list') or ''),
    }


def main():
    command = sys.argv[1] if len(sys.argv) == 2 else ''
    if command == 'enable':
        return 0 if enable() else 1
    if command == 'disable':
        return 0 if disable() else 1
    if command == 'status':
        print(json.dumps(status()))
        return 0
    print(__doc__.strip().splitlines()[-1], file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
