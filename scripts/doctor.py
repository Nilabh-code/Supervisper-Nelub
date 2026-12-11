#!/usr/bin/env python3
"""Read-only preflight; never prints credentials, vocabulary, or dictation history."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gnome_extension

def config_dir():
    if os.environ.get('SUPERWHISPER_CONFIG_DIR'):
        return Path(os.environ['SUPERWHISPER_CONFIG_DIR'])
    base = os.environ.get('XDG_CONFIG_HOME')
    return (Path(base) if base and os.path.isabs(base) else Path.home() / '.config') / 'superwhisper'

def auto_paste_enabled():
    """As general.rs reads it: autoPasteEnabled, else the legacy enablePasteResult, else on."""
    try:
        prefs = json.loads((config_dir() / 'preferences.json').read_text())
    except (OSError, ValueError):
        return True
    if not isinstance(prefs, dict):
        return True
    for key in ('autoPasteEnabled', 'enablePasteResult'):
        if isinstance(prefs.get(key), bool):
            return prefs[key]
    return True

SESSION_VARIABLES = ('WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR', 'HYPRLAND_INSTANCE_SIGNATURE', 'XDG_CURRENT_DESKTOP')

def manager_environment():
    """The systemd user manager's session variables, which the service starts with, and why they could not be read."""
    try:
        shown = subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        return {}, str(error)
    if shown.returncode != 0:
        return {}, shown.stderr.strip() or f'systemctl exited {shown.returncode}'
    # One NAME=value per line, such as WAYLAND_DISPLAY=wayland-1
    return {name: value for name, _, value in (line.partition('=') for line in shown.stdout.splitlines())
            if name in SESSION_VARIABLES and value}, None

def session():
    """The session's variables, where they came from (None when nothing names one or the manager's could not be read), and why."""
    own = {name: os.environ[name] for name in SESSION_VARIABLES if os.environ.get(name)}
    if own.get('WAYLAND_DISPLAY') and compositor_answers(own):
        return own, 'this shell', None
    manager, unreadable = manager_environment()
    if manager.get('WAYLAND_DISPLAY'):
        return manager, 'the systemd user environment', None
    if unreadable or not own.get('WAYLAND_DISPLAY'):
        return own, None, unreadable
    return own, 'this shell', None

def wayland_socket(env):
    """Where the session's compositor listens; WAYLAND_DISPLAY may be absolute."""
    return Path(env.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}') / env['WAYLAND_DISPLAY']

def compositor_answers(env):
    """Whether the session's compositor takes a connection; one that died can leave its socket file behind."""
    import socket
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(0.2)
            s.connect(str(wayland_socket(env)))
        return True
    except OSError:
        return False

def inspect(build=False):
    checks = []
    packaged = (ROOT/'bin/superwhisper').is_file()
    def add(name, ok, detail, required=True):
        checks.append(dict(name=name, status='ok' if ok else ('error' if required else 'warning'), detail=detail))
    add('platform', platform.system() == 'Linux' and platform.machine() in ('x86_64', 'aarch64'), platform.platform())
    if platform.machine() == 'aarch64':
        # The offline workers are built for ARMv8.2 with dot product (asimddp).
        try:
            features = next((line.split(':', 1)[1].split() for line in Path('/proc/cpuinfo').read_text().splitlines()
                             if line.startswith('Features')), [])
        except OSError:
            features = []
        add('cpu-dotprod', 'asimddp' in features, 'ARMv8.2 dot product' if 'asimddp' in features
            else 'Offline needs an ARMv8.2 CPU with dot product; use Cloud', required=False)
    desktop, desktop_source, unreadable = session()
    hyprland = bool(desktop.get('HYPRLAND_INSTANCE_SIGNATURE'))
    commands = ['python3', 'systemctl', 'pactl', 'pw-record', 'paplay', 'wl-copy', 'wl-paste', 'notify-send', 'ffmpeg', 'fc-cache']
    if hyprland:
        commands.append('hyprctl')
    if build:
        commands += ['git', 'curl', 'cmake', 'ninja', 'pkg-config', 'cargo', 'c++']
    for command in commands:
        found = shutil.which(command)
        add(command, bool(found), found or 'Not installed/in PATH')
    # Outside Hyprland, paste uses the RemoteDesktop portal (GNOME, KDE) or
    # wtype (wlroots compositors); without either, text stays on the clipboard.
    optional = [('busctl', 'Lock-screen check through logind')]
    # foot is the settings terminal on Hyprland. Elsewhere settings open as a
    # window, or in whichever terminal the desktop has, so its absence is no
    # warning there (Plasma users saw one on every install).
    if hyprland:
        optional.insert(0, ('foot', 'Preferred terminal for settings'))
    if not hyprland:
        optional.append(('wtype', 'Auto-paste on wlroots compositors such as Sway'))
    for command, purpose in optional:
        found = shutil.which(command)
        add(command, bool(found), found or f'Not installed; {purpose.lower()} unavailable', False)
    probe = subprocess.run(['python3', '-c',
        'import gi,cairo; gi.require_version("Gtk","4.0"); gi.require_version("Atspi","2.0"); '
        'from gi.repository import Gtk,Atspi,Gio'],
        capture_output=True, text=True, timeout=15)
    add('desktop Python bindings', probe.returncode == 0,
        'GTK4, AT-SPI, Cairo, Gio' if probe.returncode == 0 else probe.stderr.strip())
    svg = subprocess.run(['python3', '-c',
        'import gi; gi.require_version("GdkPixbuf","2.0"); from gi.repository import GdkPixbuf; '
        'raise SystemExit("svg" not in [f.get_name() for f in GdkPixbuf.Pixbuf.get_formats()])'],
        capture_output=True, text=True, timeout=15)
    add('SVG image loader', svg.returncode == 0,
        'Tray and indicator artwork' if svg.returncode == 0 else 'Install librsvg (gdk-pixbuf SVG loader)', False)
    # GNOME has no layer shell; its pill comes from the Shell extension below.
    on_gnome = 'gnome' in desktop.get('XDG_CURRENT_DESKTOP', '').lower().split(':')
    if not on_gnome:
        layer = subprocess.run(['python3', '-c',
            'import ctypes,ctypes.util\nctypes.CDLL(ctypes.util.find_library("gtk4-layer-shell") or "libgtk4-layer-shell.so.0")'],
            capture_output=True, text=True, timeout=15)
        add('layer shell', layer.returncode == 0,
            'Recording pill available' if layer.returncode == 0
            else 'gtk4-layer-shell missing; the recording pill is unavailable', False)
    gnome = gnome_extension.status()
    if gnome['gnome']:
        if not gnome['installed']:
            detail = 'Not installed; the installer adds it for the recording pill and top-bar menu'
        elif gnome['userExtensionsDisabled']:
            detail = 'Installed, but GNOME has user extensions switched off (Extensions app)'
        elif not gnome['enabled']:
            detail = f'Installed but disabled; run gnome-extensions enable {gnome_extension.UUID}'
        elif gnome['state'] and gnome['state'].upper() not in ('ACTIVE', 'ENABLED'):
            detail = f"Enabled; GNOME Shell reports {gnome['state']} (it loads at the next login)"
        elif not gnome['running']:
            detail = 'Installed and enabled; log out and back in to finish setup (the Shell has not loaded it)'
        else:
            detail = 'Installed and enabled' + (f" ({gnome['state']})" if gnome['state'] else '')
        add('GNOME Shell extension', gnome['installed'] and gnome['enabled'] and gnome['running'], detail, False)
    if desktop_source is None:
        add('desktop session', False, f'Could not read the systemd user environment ({unreadable}); run doctor from the desktop'
            if unreadable else 'No Wayland session in this shell or the systemd user environment; log in to the desktop', False)
    else:
        socket = wayland_socket(desktop)
        named = desktop['WAYLAND_DISPLAY'] + (' (Hyprland)' if hyprland else '')
        live = compositor_answers(desktop)
        add('desktop session', live, (f'Wayland session {named} from {desktop_source}'
            if live else f'Wayland session {named} from {desktop_source} has ended: nothing listens on {socket}'), False)
    if shutil.which('pactl'):
        audio = subprocess.run(['pactl', 'info'], capture_output=True, timeout=10)
        add('audio server', audio.returncode == 0, 'PipeWire/Pulse connection' if audio.returncode == 0 else 'No audio server connection', False)
    cache = Path(os.environ.get('SPIKE_CACHE', Path.home()/'.cache/superwhisper-spike'))
    binaries = ([('application', ROOT/'bin/superwhisper', True),
                 ('transcription worker', ROOT/'bin/asr-worker', True),
                 ('CPU cleanup fallback', ROOT/'bin/cleanup-worker', True),
                 ('recording indicator', ROOT/'bin/superwhisper-indicator', True)] if packaged else
                [('application', cache/'build/linux-loop/release/superwhisper-loop', True),
                 ('transcription worker', cache/'build/asr-vulkan-harness/asr-worker', True),
                 ('CPU cleanup fallback', cache/'build/cleanup-cuda/cleanup-worker', True),
                 ('recording indicator', cache/'build/linux-loop/release/superwhisper-indicator', True),
                 ('CUDA cleanup', cache/'build/sipp-cleanup/release/superwhisper-sipp-cleanup', False)])
    for name, binary, required in binaries:
        required = not build and name != 'CUDA cleanup'
        add(name, binary.is_file() and os.access(binary, os.X_OK), str(binary), required)
        if binary.is_file() and shutil.which('ldd'):
            result = subprocess.run(['ldd', str(binary)], capture_output=True, text=True, timeout=15)
            missing = [line.strip() for line in result.stdout.splitlines() if 'not found' in line]
            add(name + ' libraries', not missing and result.returncode == 0,
                '; '.join(missing) or ('Resolved' if result.returncode == 0 else 'Could not inspect shared libraries'), required)
    ort_default = ROOT/'lib/libonnxruntime.so' if packaged else cache/'toolchain/onnxruntime-linux-x64-gpu_cuda13-1.24.2/lib/libonnxruntime.so'
    ort = Path(os.environ.get('ORT_DYLIB_PATH', ort_default))
    add('ONNX runtime', ort.is_file(), str(ort), not build)
    vocab_dir = cache/'models/supervocab'
    # The int8 acoustic model replaces the fp16 one, which works until it downloads.
    present = any((vocab_dir/name).is_file() for name in
        ['wav2vec2-xlsr-espeak-distill.int8.onnx', 'wav2vec2-xlsr-espeak-distill.fp16.onnx']) and all(
        (vocab_dir/name).is_file() for name in ['vocab.json', 'g2p-encoder.int8.onnx', 'g2p-decoder.int8.onnx', 'phoneme_cost.u8'])
    # A packaged install downloads these with the vocabulary model when first
    # needed, so their absence is the expected state there, not a warning.
    add('acoustic vocabulary models', present or packaged,
        'Present' if present else 'Downloaded on demand with the optional vocabulary model', not build and not packaged)
    # No settings window shows auto-paste; off, every dictation only reaches
    # the clipboard. Missing or unreadable preferences mean the default (on).
    auto_paste = auto_paste_enabled()
    add('auto-paste', auto_paste,
        'on' if auto_paste else 'off (superwhisper general set autoPasteEnabled true)', False)
    # Single-line dictations go through Superwhisper's fcitx5 addon when it
    # runs; without it (no fcitx5, or fcitx5 not restarted since installing),
    # every dictation is pasted.
    commit = fcitx5_addon_version()
    fcitx5_running = subprocess.run(['pgrep', '-u', str(os.getuid()), '-x', 'fcitx5'],
                                    capture_output=True).returncode == 0
    add('text commit', bool(commit) or not fcitx5_running,
        f'fcitx5 addon {commit}' if commit else
        ('fcitx5 runs without the addon: dictations are pasted (rerun the installer, or restart fcitx5)'
         if fcitx5_running else 'no fcitx5: dictations are pasted'), False)
    status = daemon_status()
    # Silence removal waits for its model, which the service fetches by itself.
    model = (status.get('silence_removal') or {}).get('model')
    if model not in (None, 'installed', 'checking'):
        error = status['silence_removal'].get('error')
        add('silence removal', False, 'Downloading its voice-detection model' if model == 'downloading' else
            f"Off until the voice-detection model downloads ({error or model}); "
            'run: superwhisper models download voice-detection', False)
    # A GPU worker whose self-check failed at load runs on the CPU instead:
    # its driver computed wrong results (see app/src/gpu_check.rs).
    for worker, outcome in sorted((status.get('gpu_self_check') or {}).items()):
        add(f'GPU self-check ({worker})', outcome == 'ok',
            'GPU results correct' if outcome == 'ok' else f'{outcome}; this runs on the CPU', False)
    # Without a bind the desktop's own shortcuts are dead, yet the helper runs.
    shortcuts = daemon_status('shortcuts_get')
    refused = shortcuts.get('desktop_error')
    if refused:
        add('desktop shortcuts', False, f'The desktop refused them: {refused}', False)
    if shortcuts.get('desktop_unbound'):
        why = shortcuts.get('desktop_unavailable') or {}
        add('desktop shortcuts bound', False, 'The desktop has no key for: '
            + ', '.join(f'{k} ({why[k]})' if k in why else k for k in shortcuts['desktop_unbound']))
    if on_gnome:
        route = shortcuts.get('desktop_route')
        if route == 'portal':
            add('shortcut route', not refused, 'GlobalShortcuts portal', False)
        elif route == 'gnome-keybindings':
            hold = (shortcuts.get('desktop') or {}).get('hold')
            why = (shortcuts.get('desktop_unavailable') or {}).get('hold') or 'not set'
            add('shortcut route', not refused, 'GNOME custom keybindings (this GNOME has no GlobalShortcuts portal); push to talk '
                + (f'registered through the Shell extension ({hold})' if hold else f'is not registered: {why}'), False)
        else:
            add('shortcut route', False, 'Neither the GlobalShortcuts portal nor GNOME custom keybindings work'
                if shortcuts else 'Superwhisper is not running, so the shortcut route is unknown', False)
    desktop_keys = shortcuts.get('desktop') or {}
    if (shortcuts.get('shortcuts') or {}).get('cancel') == 'Escape' and desktop_keys:
        held = desktop_keys.get('cancel')
        needs = 'the Shell extension (enable it, then log out and back in)' if on_gnome else "Plasma's shortcut service"
        add('cancel key', held == 'Escape', 'Escape, held only while recording' if held == 'Escape'
            else f"{held or 'none'} for now; Escape while recording needs {needs}", False)
    for relative in ['scripts/capture-field.py', 'assets/sounds/Start.wav']:
        add('resource ' + relative, (ROOT/relative).is_file(), relative)
    return dict(ready=not any(c['status']=='error' for c in checks), checks=checks)

def daemon_status(command='status'):
    """The running service's reply to a command, or {} when it doesn't answer."""
    import socket
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}'))
    path = Path(os.environ.get('SUPERWHISPER_RUNTIME', runtime/'superwhisper-dev'))/'control.sock'
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(2)
            s.connect(str(path))
            s.sendall(json.dumps({'version': 1, 'command': command}).encode() + b'\n')
            data = b''
            while not data.endswith(b'\n'):
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
        return json.loads(data)
    except (OSError, ValueError):
        return {}

def fcitx5_addon_version():
    """The running fcitx5 addon's version, or '' when it doesn't answer."""
    import socket
    path = Path(os.environ.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')) / 'superwhisper-fcitx5.sock'
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect(str(path))
            s.sendall(b'VERSION\n')
            return s.recv(64).decode().strip()
    except OSError:
        return ''

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--build', action='store_true', help='Check build tools; built artifacts are optional')
    args = parser.parse_args()
    report = inspect(args.build)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for check in report['checks']:
            print(f"{check['status'].upper():7} {check['name']}: {check['detail']}")
        print('Preflight passed' if report['ready'] else 'Resolve errors before installing')
    return 0 if report['ready'] else 1

if __name__ == '__main__':
    raise SystemExit(main())
