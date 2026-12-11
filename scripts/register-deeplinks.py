#!/usr/bin/env python3
"""Register the installed launcher for website activation links, without touching shortcuts."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import time

parser = argparse.ArgumentParser()
parser.add_argument('launcher', type=Path)
parser.add_argument('--development', action='store_true')
args = parser.parse_args()
launcher = args.launcher.absolute()
if not launcher.is_file() or not os.access(launcher, os.X_OK):
    raise SystemExit('Launcher must be an installed executable')
if any(c in str(launcher) for c in '\n\r\x00'):
    raise SystemExit('Invalid launcher path')
# Desktop Exec quoting (not shell quoting); literal percent signs need escaping.
quoted = str(launcher).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%')
data = Path(os.environ.get('XDG_DATA_HOME') or Path.home()/'.local/share')
applications = data/'applications'
applications.mkdir(parents=True, exist_ok=True)
name = 'superwhisper-dev-url.desktop' if args.development else 'superwhisper-url.desktop'
schemes = ['superwhisper', 'superwhisper-debug'] if args.development else ['superwhisper']
entry = applications/name
entry.write_text('[Desktop Entry]\nType=Application\nName=Superwhisper License Activation\n'
    f'Exec="{quoted}" open-url %u\nIcon=superwhisper\nTerminal=false\nNoDisplay=true\n'
    'MimeType=' + ''.join(f'x-scheme-handler/{scheme};' for scheme in schemes) + '\n')
if shutil.which('update-desktop-database'):
    subprocess.run(['update-desktop-database', str(applications)], check=True)
config = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home()/'.config')
mime = config/'mimeapps.list'
if mime.is_file():
    shutil.copy2(mime, mime.with_name(f'mimeapps.list.superwhisper-backup-{time.time_ns()}'))
for scheme in schemes:
    subprocess.run(['xdg-mime', 'default', name, f'x-scheme-handler/{scheme}'], check=True)
print('Registered Superwhisper activation links')
