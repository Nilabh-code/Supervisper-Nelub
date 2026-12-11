#!/usr/bin/env python3
"""Desktop integration for sessions without Hyprland (GNOME, KDE and others).

Speaks the worker protocol with the daemon: one JSON request per stdin line,
one reply per stdout line. It provides:
- focus: the focused window's PID, class and terminal role, from KWin on KDE
  Plasma and otherwise AT-SPI;
- clipboard: the RemoteDesktop portal's clipboard, for desktops (GNOME) whose
  compositor gives background clients no clipboard access;
- paste: the chosen chord (Ctrl+V, Shift+Insert or Ctrl+Shift+V) through the
  RemoteDesktop portal, after releasing Alt, Super and Shift;
- bind: global shortcuts through the GlobalShortcuts portal, whose activations
  go straight to the daemon's control socket; on GNOME before 48, which has no
  such portal, GNOME custom keybindings that run `superwhisper record` (gnome_keys.py),
  and push to talk through the GNOME Shell extension.
Each part is best effort. A missing portal or accessibility bus only reports
that capability as unavailable, and the daemon falls back to the clipboard.
"""
import json
import os
from pathlib import Path
import queue
import socket
import sys
import threading

import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gnome_keys

try:
    gi.require_version('Atspi', '2.0')
    from gi.repository import Atspi
except (ImportError, ValueError):
    Atspi = None

# GNOME needs a reverse-DNS id (g_application_id_is_valid) matching its .desktop file.
APP_ID = 'com.superwhisper.Superwhisper'
# The portal registers KDE shortcuts under the app ID; the old name's are migrated.
KDE_COMPONENT = APP_ID
LEGACY_KDE_COMPONENT = 'superwhisper'
PORTAL = 'org.freedesktop.portal.Desktop'
PORTAL_PATH = '/org/freedesktop/portal/desktop'
KGLOBALACCEL = 'org.kde.kglobalaccel'
KEYBOARD = 1
PERSIST_UNTIL_REVOKED = 2
CONTROL_L, SHIFT_L, KEY_V, INSERT = 0xffe3, 0xffe1, 0x0076, 0xff63
# Released before the chord: a modifier still held from the shortcut would
# otherwise join it (Ctrl+Alt+V). Alt_L, Alt_R, Super_L, Super_R, Shift_L, Shift_R.
RELEASE = (0xffe9, 0xffea, 0xffeb, 0xffec, 0xffe1, 0xffe2)
CHORDS = {'ctrl+v': (CONTROL_L, KEY_V), 'shift+insert': (SHIFT_L, INSERT),
          'ctrl+shift+v': (CONTROL_L, SHIFT_L, KEY_V)}
# Desktop shells expose their own accessible windows (GNOME's overview and
# panels); they are never a paste target.
SHELLS = {'gnome-shell', 'plasmashell', 'kwin_wayland', 'kwin_x11', 'mutter-x11-frames'}
TERMINALS = ('terminal', 'konsole', 'ptyxis', 'kgx', 'console', 'foot', 'alacritty',
             'kitty', 'ghostty', 'wezterm', 'tilix', 'terminator', 'xterm', 'urxvt', 'st-256color',
             'warp', 'rio')


def runtime_dir():
    return Path(os.environ.get('SUPERWHISPER_RUNTIME')
                or Path(os.environ['XDG_RUNTIME_DIR']) / 'superwhisper')


def config_dir():
    if os.environ.get('SUPERWHISPER_CONFIG_DIR'):
        return Path(os.environ['SUPERWHISPER_CONFIG_DIR'])
    base = os.environ.get('XDG_CONFIG_HOME')
    return (Path(base) if base and os.path.isabs(base) else Path.home() / '.config') / 'superwhisper'


# GNOME's bind call waits for the user in its dialog, however long that takes.
BIND_TIMEOUT_MS = 30 * 60 * 1000
HOLD_NAME = 'com.superwhisper.ShellOverlay'
HOLD_PATH = '/com/superwhisper/Hold'
HOLD_INTERFACE = 'com.superwhisper.Hold'
# The extension's Hold version that holds a bare key and the cancel key while recording.
SHELL_VERSION = 2

bus = None
sender = ''
serial = 0
registry_error = None


def handle_token():
    global serial
    serial += 1
    return f'superwhisper{os.getpid()}_{serial}'


def portal_version(interface):
    try:
        reply = bus.call_sync(PORTAL, PORTAL_PATH, 'org.freedesktop.DBus.Properties', 'Get',
                              GLib.Variant('(ss)', (interface, 'version')),
                              None, Gio.DBusCallFlags.NONE, 2000, None)
        return reply.unpack()[0]
    except GLib.Error:
        return 0


def portal_request(interface, method, build, done, timeout=-1):
    """Call a portal method that answers through a Request object's Response."""
    token = handle_token()
    path = f'{PORTAL_PATH}/request/{sender}/{token}'
    subscription = None

    def response(_connection, _sender, _path, _interface, _signal, parameters):
        bus.signal_unsubscribe(subscription)
        code, results = parameters.unpack()
        done(code, results)

    subscription = bus.signal_subscribe(PORTAL, 'org.freedesktop.portal.Request', 'Response',
                                        path, None, Gio.DBusSignalFlags.NONE, response)

    def called(connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error:
            bus.signal_unsubscribe(subscription)
            done(2, {})

    bus.call(PORTAL, PORTAL_PATH, interface, method, build(token), None,
             Gio.DBusCallFlags.NONE, timeout, None, called)
    return path


def portal_signal(interface, name, callback):
    bus.signal_subscribe(PORTAL, interface, name, PORTAL_PATH, None,
                         Gio.DBusSignalFlags.NONE,
                         lambda *args: callback(args[-1].unpack()))


class Control:
    """Ordered, write-only delivery to the daemon. Waiting for its reply here
    could deadlock: starting a recording asks this process for focus."""

    def __init__(self):
        self.events = queue.Queue()
        threading.Thread(target=self.run, daemon=True).start()

    def send(self, request):
        self.events.put(request)

    def run(self):
        while True:
            request = self.events.get()
            try:
                with socket.socket(socket.AF_UNIX) as connection:
                    connection.settimeout(2)
                    connection.connect(str(runtime_dir() / 'control.sock'))
                    connection.sendall((json.dumps(request) + '\n').encode())
                    connection.recv(4096)
            except OSError as error:
                print(f'Superwhisper shortcut: {error}', file=sys.stderr)


class Shortcuts:
    INTERFACE = 'org.freedesktop.portal.GlobalShortcuts'

    # Binds arriving closer together than this go to the desktop as one, so
    # stepping through presets, or the daemon and the installer binding at
    # start, raise one dialog rather than one each.
    SETTLE_MS = 800
    # The same keys asked for again after this long (`shortcuts apply`) replace a dialog nobody answered.
    REASK_US = 60_000_000
    ASK_AGAIN = "GNOME's dialog was cancelled or is still open; change a key or run `superwhisper shortcuts apply` to ask again"

    def __init__(self, control):
        self.control = control
        self.available = portal_version(self.INTERFACE) > 0
        self.session = None
        self.wanted = None
        self.sent = None
        self.applied = None
        # KDE: the shortcuts bound before this daemon started, from the daemon
        # when its saved ones differ, standing in for `applied` on the first bind.
        self.assumed = None
        self.pending = False
        # The BindShortcuts request in flight: its path and when it was sent.
        self.request = None
        self.sent_at = 0
        # The ids GNOME lists as held in this session: a dialog for older keys is not the wanted ones.
        self.held = set()
        self.timer = 0
        self.triggers = {}
        self.active = {}
        self.count = 0
        self.error = None
        self.paused = None
        self.pause_timer = 0
        # GNOME, paused: the session is closed, which releases its keys, and
        # the next one binds even what the desktop already has, until a bind
        # there succeeds.
        self.released = False
        self.rebind = False
        self.create_retried = False
        self.known = set()
        self.reopened = None
        # Whether the current session has had a bind (GNOME allows one), and
        # whether the one in flight is a second.
        self.session_used = False
        self.second_bind = False
        self.legacy_done = False
        # A bind has been answered, so empty triggers mean no keys, not not yet.
        self.answered = False
        # GNOME before 48: custom keybindings instead of the portal.
        self.custom = None
        self.custom_wanted = None
        # Push to talk there: the Shell extension's grab, and why it is not set.
        self.hold = ''
        self.hold_reason = None
        # Plasma: why a wanted key is not ours, {id: 'used by Klipper: Action'}.
        self.taken = {}
        # Escape is the cancel key only while recording: the extension (GNOME)
        # or Plasma's shortcut service holds it then. cancel_row is the
        # desktop's fallback row, which carries that key as while_recording.
        self.raw = None
        self.cancel_row = None
        self.shell = False
        self.cancelling = False
        self.plasma_cancel = False
        if not self.available:
            self.use_custom_keys()
            self.watch_shell()
            return
        if gnome():
            # Upgraded to a GNOME with the portal: our old entries would fire twice.
            self.drop_custom_keys()
            self.watch_shell()
        if not gnome():
            self.clear_stale_escape()
        # Keys a recorder paused before this process last stopped (a crash,
        # a restart) go back now.
        self.resume()
        portal_signal(self.INTERFACE, 'Activated', self.activated)
        portal_signal(self.INTERFACE, 'Deactivated', self.deactivated)
        portal_signal(self.INTERFACE, 'ShortcutsChanged', self.changed)
        self.open_session()

    def use_custom_keys(self):
        command = gnome_keys.launcher()
        if not (gnome() and command):
            return
        try:
            store = gnome_keys.Store()
            if store.available():
                self.custom = (store, command)
        except ImportError:
            return
        if self.custom:
            for name, callback in (('Activated', self.hold_down), ('Deactivated', self.hold_up)):
                bus.signal_subscribe(HOLD_NAME, HOLD_INTERFACE, name, HOLD_PATH, None,
                                     Gio.DBusSignalFlags.NONE, lambda *_args, callback=callback: callback())

    def watch_shell(self):
        """GNOME's extension may load after this process: bind again when it appears or goes."""
        if not gnome():
            return
        bus.signal_subscribe(HOLD_NAME, HOLD_INTERFACE, 'Cancel', HOLD_PATH, None,
                             Gio.DBusSignalFlags.NONE, lambda *_args: self.cancel_down())
        Gio.bus_watch_name(Gio.BusType.SESSION, HOLD_NAME, Gio.BusNameWatcherFlags.NONE,
                           lambda *_args: self.shell_changed(True), lambda *_args: self.shell_changed())

    def shell_changed(self, appeared=False, tries=0):
        self.shell = (self.shell_property('Version') or 0) >= SHELL_VERSION
        if self.raw is not None:
            self.place(self.raw)
        elif self.custom:
            self.apply_custom()
        # A name that just appeared may not answer yet, or SetCancel failed: asked again a few times.
        if appeared and not self.shell and tries < 5:
            GLib.timeout_add_seconds(1, lambda: self.shell_changed(True, tries + 1) and False)

    def cancel_down(self):
        if self.paused is None:
            self.event('cancel', 'down', 'cancel')

    def effective(self, rows):
        """The rows for the desktop's own shortcuts: with the extension holding
        Escape while recording, the fallback Shift+Escape row is not sent."""
        cancel = next((row for row in rows if row['id'] == 'cancel' and row.get('while_recording')), None)
        self.cancel_row = cancel
        if not (gnome() and self.shell):
            return rows
        try:
            bus.call_sync(HOLD_NAME, HOLD_PATH, HOLD_INTERFACE, 'SetCancel',
                          GLib.Variant('(s)', (cancel['while_recording'] if cancel else '',)),
                          GLib.VariantType('(b)'), Gio.DBusCallFlags.NO_AUTO_START, 2000, None)
        except GLib.Error:
            self.shell = False
            return rows
        return [row for row in rows if row is not cancel]

    def cancellable(self, active):
        self.cancelling = active
        self.sync_cancel()

    def sync_cancel(self):
        """Plasma: Escape is the cancel key only while a dictation can be cancelled."""
        row = self.cancel_row
        if not row or gnome() or not self.available or self.paused is not None or 'cancel' not in self.stored():
            return
        if self.cancelling:
            # A key another shortcut holds is not taken: Shift+Escape then, so cancel still works.
            self.assign(dict(row, trigger=row['while_recording'])) or self.assign(row)
        else:
            self.clear('cancel')
        self.plasma_cancel = True

    def clear_stale_escape(self):
        """A helper killed while recording leaves Escape on cancel in Plasma's service."""
        if self.stored().get('cancel', ('', []))[1] == [qt_key('Escape')]:
            self.clear('cancel')

    def shown(self):
        """The triggers to report: Escape counts as held for cancel where it is held while recording."""
        triggers = dict(self.triggers)
        if self.cancel_row and triggers and ((gnome() and self.shell) or self.plasma_cancel):
            triggers['cancel'] = self.cancel_row['while_recording']
        return triggers

    def drop_custom_keys(self):
        try:
            store = gnome_keys.Store()
            if store.available():
                gnome_keys.remove(store)
        except (ImportError, GLib.Error):
            pass

    @property
    def route(self):
        return 'portal' if self.available else 'gnome-keybindings' if self.custom else None

    def apply_custom(self):
        wanted = {row['id']: row['trigger'] for row in self.custom_wanted or [] if row.get('trigger')}
        try:
            applied = gnome_keys.sync(wanted, self.custom[1], self.custom[0], paused=self.paused is not None)
            self.error = None
        except GLib.Error as error:
            applied, self.error = {}, f'GNOME keybindings: {error.message}'
        self.apply_hold()
        self.triggers = {**applied, 'hold': self.hold}

    def apply_hold(self):
        """Custom keybindings see only key-down: the extension grabs push to talk."""
        row = next((row for row in self.custom_wanted or [] if row['id'] == 'hold' and row.get('trigger')), None)
        target, self.hold_reason = gnome_keys.hold(row['trigger']) if row else (None, None)
        # A shell still running the extension from before bare keys would hold a bare key for ever.
        if target and not target[1] and (self.shell_property('Version') or 0) < SHELL_VERSION:
            target, self.hold_reason = None, 'log out and back in to enable hold'
        if self.paused is not None:
            target = None
        accelerator, modifiers = target or ('', 0)
        try:
            bound = bus.call_sync(HOLD_NAME, HOLD_PATH, HOLD_INTERFACE, 'Bind',
                                  GLib.Variant('(su)', (accelerator, modifiers)), GLib.VariantType('(b)'),
                                  Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()[0]
        except GLib.Error:
            bound = None
        self.hold = accelerator if bound else ''
        if target and bound is None:
            self.hold_reason = 'log out and back in to enable hold'
        elif target and not bound:
            self.hold_reason = self.shell_property('BindError') or f'GNOME would not grab {accelerator}; another shortcut may use it'

    @staticmethod
    def shell_property(name):
        """A property of the extension's Hold object, or None when it is not running."""
        try:
            return bus.call_sync(HOLD_NAME, HOLD_PATH, 'org.freedesktop.DBus.Properties', 'Get',
                                 GLib.Variant('(ss)', (HOLD_INTERFACE, name)), GLib.VariantType('(v)'),
                                 Gio.DBusCallFlags.NO_AUTO_START, 2000, None).unpack()[0]
        except GLib.Error:
            return None

    def hold_down(self):
        if self.hold and self.paused is None and 'hold' not in self.active:
            self.count += 1
            self.active['hold'] = f'gnome-{self.count}'
            self.event('hold', 'down', self.active['hold'])

    def hold_up(self):
        if 'hold' in self.active:
            self.event('hold', 'up', self.active.pop('hold'))

    def pause_custom(self, paused):
        if self.pause_timer:
            GLib.source_remove(self.pause_timer)
            self.pause_timer = 0
        self.paused = {} if paused else None
        self.apply_custom()
        if paused:
            self.pause_timer = GLib.timeout_add_seconds(self.PAUSE_LIMIT_S, self.expired)

    def open_session(self):
        portal_request(self.INTERFACE, 'CreateSession', lambda token: GLib.Variant('(a{sv})', ({
            'handle_token': GLib.Variant('s', token),
            'session_handle_token': GLib.Variant('s', handle_token()),
        },)), self.created)

    def created(self, code, results):
        if code != 0:
            self.error = f'CreateSession response {code}'
            # Reopening after a pause: tried once more before shortcuts are
            # given up on, as GNOME then holds none of them.
            if self.rebind and not self.create_retried:
                self.create_retried = True
                GLib.timeout_add_seconds(2, lambda: self.open_session() and False)
                return
            self.available = False
            return
        self.session = results['session_handle']
        self.held = set()
        self.session_used = False
        self.answered = False
        self.create_retried = False
        # Paused again before this session was open.
        if self.release():
            return
        if self.wanted is not None:
            self.flush()

    def bind(self, shortcuts):
        self.raw = shortcuts
        self.place(shortcuts)

    def place(self, shortcuts):
        shortcuts = self.effective(shortcuts)
        if self.custom:
            self.custom_wanted = shortcuts
            self.apply_custom()
            return
        self.wanted = shortcuts
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(self.SETTLE_MS, self.settled)

    def settled(self):
        self.timer = 0
        self.flush()
        return False

    def flush(self):
        # One request at a time, and none for what the desktop already has.
        if not self.session or self.wanted is None or self.timer:
            return
        if self.sent is not None:
            # A second request would stack its dialog on the open one: newer keys wait for its answer.
            if gnome() and self.wanted == self.sent:
                if GLib.get_monotonic_time() - self.sent_at > self.REASK_US:
                    self.reopen()
                return
            self.pending = True
            return
        if self.wanted == self.applied and not self.rebind:
            return
        # GNOME refuses a second bind on a session: this one goes to a new one.
        if self.session_used and gnome():
            self.reopen()
            return
        if not self.legacy_done and not gnome():
            self.forget_legacy_kde()
        shortcuts = self.sent = self.wanted
        rows = []
        for shortcut in shortcuts:
            options = {'description': GLib.Variant('s', shortcut['description'])}
            if shortcut.get('trigger'):
                options['preferred_trigger'] = GLib.Variant('s', shortcut['trigger'])
            rows.append((portal_id(shortcut), options))
        # Plasma forgets a shortcut a bind leaves out (push to talk on a lone
        # modifier), then asks about it as new when it returns, in a dialog that
        # takes focus mid-step. Ones it already knows stay in, without a key.
        sent = {shortcut['id'] for shortcut in shortcuts}
        stored = self.stored()
        # Plasma shows its dialog for the others; what the user picks there is theirs.
        self.known = set(stored)
        for shortcut, (description, _keys) in stored.items():
            if shortcut not in sent:
                rows.append((shortcut, {'description': GLib.Variant('s', description)}))
        self.second_bind, self.session_used = self.session_used, True
        session = self.session
        self.sent_at = GLib.get_monotonic_time()
        # An answer from a session since closed is stale.
        self.request = portal_request(self.INTERFACE, 'BindShortcuts', lambda token: GLib.Variant(
            '(oa(sa{sv})sa{sv})', (self.session, rows, '', {'handle_token': GLib.Variant('s', token)})),
            lambda code, results: session == self.session and self.bound(code, results), BIND_TIMEOUT_MS)

    def forget_legacy_kde(self):
        """Plasma holds the old component's keys and flags the new component's
        as conflicts, leaving them with no key: removed before the first bind,
        which takes the keys from settings."""
        self.legacy_done = True
        try:
            actions = self.accel('allActionsForComponent', GLib.Variant('(as)', ([LEGACY_KDE_COMPONENT],)),
                                 '(aas)').unpack()[0]
            for action in actions:
                self.accel('unregister', GLib.Variant('(ss)', (LEGACY_KDE_COMPONENT, action[1])), '(b)')
        except GLib.Error:
            pass

    def bound(self, code, results):
        # Where GNOME is not detected, its refusal of a second bind (response 2,
        # no dialog) is answered with a fresh session, once per change.
        if code == 2 and self.second_bind and self.reopened != self.sent:
            self.reopened = self.sent
            self.sent = None
            self.reopen()
            return
        self.error = None if code == 0 else f'BindShortcuts response {code}'
        self.request = None
        self.answered = True
        if code == 0:
            # A host registry timeout at login is moot once the desktop has taken the bind.
            global registry_error
            registry_error = None
        if gnome() and self.session:
            self.list_shortcuts()
        if code != 0 and (self.rebind or gnome()):
            # A fresh session holds none of the keys, and settings say so; the
            # same settings bind again rather than being skipped.
            self.triggers = {}
            self.applied = None
        if code == 0:
            self.reopened = None
            self.rebind = False
            previous, self.applied = self.applied, self.sent
            # Plasma keeps a known shortcut's key on the first bind: compared
            # with what was bound before, keys changed while no daemon ran are
            # assigned, and keys the user set in Plasma are left alone.
            if previous is None and self.assumed is not None and not gnome():
                previous = self.assumed
            self.assumed = None
            self.triggers = self.descriptions(results.get('shortcuts', []))
            self.held = {row[0] for row in results.get('shortcuts', [])}
            # Plasma's reply gives a known shortcut's default key; what fires is what it holds.
            for shortcut, (_description, keys) in self.stored().items():
                if shortcut in self.triggers:
                    self.triggers[shortcut] = qt_text(keys[0]) if keys else ''
            # Cleared first: a key moving between two of our shortcuts (toggle
            # taking push to talk's key) is free by the time it is assigned.
            for shortcut in self.dropped(previous, self.sent) if previous is not None else []:
                self.clear(shortcut)
                # Turned off while paused: not given its old key back.
                self.forget_paused(shortcut)
            ignored = self.ignored(previous, self.sent) if previous is not None else []
            kept = [row for row in ignored if row['id'] in self.known]
            # Each one tried, so one taken key does not leave the others unset.
            assigned = [self.assign(row) for row in kept]
            if not all(assigned) or (ignored and not self.known and not gnome()):
                self.configure()
            # Keys a resume could not give back yet (KDE's shortcut service
            # was not up) are tried again once the desktop has answered.
            if self.paused is None and self.paused_path().exists():
                self.resume()
            self.taken = self.conflicts()
            self.sync_cancel()
        self.sent = None
        # Paused while this bind was in flight: released now; resuming binds
        # whatever is wanted by then.
        if self.release():
            self.pending = False
            return
        if self.pending:
            self.pending = False
            self.flush()

    def changed(self, parameters):
        # The user reassigned a shortcut in the desktop's own settings.
        session, shortcuts = parameters
        if session == self.session and self.paused is None:
            # GNOME sends this when the user adds the keys, even after a bind answered refused.
            self.error = None
            global registry_error
            registry_error = None
            # Merged: Plasma lists every shortcut, but a partial list must not
            # drop the others.
            self.triggers.update(self.descriptions(shortcuts))
            self.held |= {row[0] for row in shortcuts}

    # A shortcut recorder is open in settings. Plasma acts on a key bound
    # globally before any window sees it, so pressing Superwhisper's own
    # toggle there started a dictation instead of being recorded. Our keys are
    # cleared while it records, and kept on disk until they are back.
    PAUSE_LIMIT_S = 120

    @staticmethod
    def paused_path():
        return config_dir() / 'shortcuts-paused.json'

    def pause(self, paused):
        if not paused:
            self.resume()
            return
        if self.paused is None:
            current = {shortcut: {'description': description, 'keys': keys,
                                  'trigger': self.triggers.get(shortcut, '')}
                       for shortcut, (description, keys) in self.stored().items() if keys}
            # Keys a resume could not give back yet are already empty in KDE,
            # so they are not in `current`: kept from the file, or they would
            # be lost for good.
            self.paused = {**self.read_paused(), **current}
            self.save_paused(self.paused)
            for shortcut, saved in current.items():
                self.set_keys(shortcut, saved['description'], [])
        self.release()
        # However the recorder ends, nothing stays paused for long.
        if self.pause_timer:
            GLib.source_remove(self.pause_timer)
        self.pause_timer = GLib.timeout_add_seconds(self.PAUSE_LIMIT_S, self.expired)

    def release(self):
        """GNOME has no shortcut service to clear keys through, and holds them
        for the session: closed, it lets the recorder have them. Resuming
        binds in a new session, where GNOME gives back the keys it knows
        without asking. Done once nothing is in flight (a bind, a
        session opening), from pause() or when that settles; whether it was."""
        if (not gnome() or self.paused is None or self.released or not self.session
                or self.sent is not None):
            return False
        self.released = True
        # A held key's release would come from the closed session.
        for shortcut, token in self.active.items():
            self.event(shortcut, 'up', token)
        self.active.clear()
        old, self.session = self.session, None
        bus.call(PORTAL, old, 'org.freedesktop.portal.Session', 'Close', None, None,
                 Gio.DBusCallFlags.NONE, -1, None, None)
        return True

    def expired(self):
        self.pause_timer = 0
        if self.custom:
            self.pause_custom(False)
        else:
            self.resume()
        return False

    def resume(self):
        if self.pause_timer:
            GLib.source_remove(self.pause_timer)
            self.pause_timer = 0
        if self.released:
            self.released = False
            self.rebind = True
            self.open_session()
        paused = self.paused
        if paused is None:
            paused = self.read_paused()
            if not paused:
                return
        self.paused = None
        stored = self.stored()
        # Kept on disk until each is back: with KDE's shortcut service not up
        # yet, or a call failing, they would otherwise stay empty for good.
        left = {}
        for shortcut, saved in paused.items():
            if shortcut not in stored:
                left[shortcut] = saved
            # A key recorded meanwhile (or set in the desktop's settings) wins.
            elif not stored[shortcut][1]:
                if not self.set_keys(shortcut, saved['description'], saved['keys']):
                    left[shortcut] = saved
                elif saved.get('trigger'):
                    self.triggers[shortcut] = saved['trigger']
        self.save_paused(left)

    def forget_paused(self, shortcut):
        if self.paused is not None:
            self.paused.pop(shortcut, None)
            self.save_paused(self.paused)
            return
        saved = self.read_paused()
        if shortcut in saved:
            saved.pop(shortcut)
            self.save_paused(saved)

    def read_paused(self):
        """The keys a pause saved, {} when there is no file. Entries that are
        not what pause() writes (a hand edit) are left out, never fatal."""
        try:
            saved = json.loads(self.paused_path().read_text())
        # RecursionError too: a deeply nested hand edit must not stop the helper.
        except (OSError, ValueError, RecursionError):
            return {}
        if not isinstance(saved, dict):
            return {}
        def text(value):
            # A lone surrogate ("\ud800") parses but can't go over D-Bus.
            if not isinstance(value, str):
                return False
            try:
                value.encode()
            except UnicodeEncodeError:
                return False
            return True
        def valid(entry):
            keys = entry.get('keys') if isinstance(entry, dict) else None
            return (text(entry.get('description')) and isinstance(keys, list)
                    # Qt key codes, as KDE's shortcut service stores them; anything
                    # else would fail building the D-Bus call and stop the helper.
                    and all(type(key) is int and 0 <= key < 2 ** 31 for key in keys)
                    and text(entry.get('trigger', '')))
        return {shortcut: entry for shortcut, entry in saved.items()
                if text(shortcut) and isinstance(entry, dict) and valid(entry)}

    def save_paused(self, paused):
        try:
            if paused:
                path = self.paused_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                # Written aside and renamed, so a crash mid-write never leaves
                # a truncated file that reads as nothing paused.
                temporary = path.with_name(path.name + '.tmp')
                temporary.write_text(json.dumps(paused))
                os.replace(temporary, path)
            else:
                self.paused_path().unlink()
        except OSError:
            pass

    def set_keys(self, shortcut, description, keys):
        try:
            self.accel('setForeignShortcutKeys', GLib.Variant('(asa(ai))', (
                [KDE_COMPONENT, shortcut, 'Superwhisper', description], [([key],) for key in keys])), None)
            return True
        except GLib.Error:
            return False

    def ignored(self, previous, sent):
        """A shortcut the user changed that the desktop did not take. Plasma
        asks only about shortcuts it has not seen: once one is known (bound
        before, or its dialog cancelled), a new preferred trigger is ignored
        and only the desktop's own settings can change it."""
        before = {row['id']: row.get('trigger') for row in previous}
        return [row for row in sent
                if row.get('trigger') and row.get('trigger') != before.get(row['id'])
                and not same_key(row['trigger'], self.triggers.get(row['id'], ''))]

    def dropped(self, previous, sent):
        """Shortcuts the user turned off, or moved to a key the desktop cannot
        bind, since the last bind. Plasma would keep their old key."""
        now = {row['id'] for row in sent if row.get('trigger')}
        return [row['id'] for row in previous if row.get('trigger') and row['id'] not in now]

    def accel(self, method, arguments, reply, path='/kglobalaccel', interface='org.kde.KGlobalAccel'):
        # Never started on demand: elsewhere (GNOME with KDE's libraries) a
        # kglobalaccel D-Bus starts would grab nothing, yet answer as if bound.
        return bus.call_sync(KGLOBALACCEL, path, interface, method, arguments,
                             GLib.VariantType(reply) if reply else None,
                             Gio.DBusCallFlags.NO_AUTO_START, 2000, None)

    def stored(self):
        """Our shortcuts in KDE's shortcut service, as {id: (description,
        its first keys)}; empty on other desktops."""
        try:
            path = self.accel('getComponent', GLib.Variant('(s)', (KDE_COMPONENT,)), '(o)').unpack()[0]
            infos = self.accel('allShortcutInfos', None, '(a(ssssssaiai))', path,
                               'org.kde.kglobalaccel.Component').unpack()[0]
        except GLib.Error:
            return {}
        return {info[0]: (info[1], [k for k in info[6] if k]) for info in infos}

    def clear(self, shortcut):
        description, keys = self.stored().get(shortcut, ('', []))
        if not keys:
            return
        try:
            self.accel('setForeignShortcutKeys', GLib.Variant('(asa(ai))', (
                [KDE_COMPONENT, shortcut, 'Superwhisper', description], [])), None)
        except GLib.Error:
            return
        self.triggers[shortcut] = ''

    def conflicts(self):
        """Wanted keys that another KDE component holds, as {id: reason}; nothing is taken from it."""
        try:
            paths = self.accel('allComponents', None, '(ao)').unpack()[0]
        except GLib.Error:
            return {}
        owners = {}
        for path in paths:
            try:
                infos = self.accel('allShortcutInfos', None, '(a(ssssssaiai))', path,
                                   'org.kde.kglobalaccel.Component').unpack()[0]
            except GLib.Error:
                continue
            for info in infos:
                if info[2] not in (KDE_COMPONENT, LEGACY_KDE_COMPONENT):
                    for key in info[6]:
                        owners.setdefault(key, f'used by {info[3]}: {info[1]}')
        return {row['id']: owners[qt_key(row['trigger'])] for row in self.applied or []
                if row.get('trigger') and qt_key(row['trigger']) in owners
                and not same_key(row['trigger'], self.triggers.get(row['id'], ''))}

    def assign(self, row):
        """Give a shortcut Plasma kept the key the user chose, the way its own
        shortcut settings do. Declines a key another shortcut holds, and any
        desktop without KDE's shortcut service."""
        key = qt_key(row['trigger'])
        if key is None:
            return False
        action = [KDE_COMPONENT, row['id'], 'Superwhisper', row['description']]
        call = self.accel
        # Superwhisper's settings decide which of its shortcuts has a key, so
        # one of ours still holding it (push to talk, as the toggle takes it
        # over) gives it up. Another application's is never taken.
        for other, (_description, keys) in self.stored().items():
            if other != row['id'] and key in keys:
                self.clear(other)
        try:
            if not call('globalShortcutAvailable', GLib.Variant('((ai)s)', ((([key],), KDE_COMPONENT))),
                        '(b)').unpack()[0]:
                return False
            call('setForeignShortcutKeys', GLib.Variant('(asa(ai))', (action, [([key],)])), None)
            keys = call('shortcutKeys', GLib.Variant('(as)', (action,)), '(a(ai))').unpack()[0]
        except GLib.Error:
            return False
        # Sequences come back padded to four keys: [Ctrl+Alt+Space, 0, 0, 0].
        if not (keys and keys[0][0][:1] == [key]):
            return False
        # Reported at once: Plasma's ShortcutsChanged can lag or not come.
        self.triggers[row['id']] = spelled(row['trigger'])
        return True

    def list_shortcuts(self):
        """What GNOME holds for this session after a bind: its reply to a bind
        the user answered late, or cancelled, does not say."""
        session = self.session

        def listed(code, results):
            if code == 0 and session == self.session and self.paused is None:
                self.triggers = self.descriptions(results.get('shortcuts', []))
                self.held = {row[0] for row in results.get('shortcuts', [])}
                # Keys held for every wanted shortcut: the bind's refusal (GNOME's response 2) is stale.
                if all(self.triggers.get(s['id']) for s in self.wanted or [] if s.get('trigger')):
                    self.error = None
                    # Moot once the desktop holds every key, as after a bind it took.
                    global registry_error
                    registry_error = None
                # Keys held, but older ones (a stale dialog's Add): the newest are asked for again.
                elif self.held and self.sent is None:
                    self.applied = None
                    self.flush()
        portal_request(self.INTERFACE, 'ListShortcuts', lambda token: GLib.Variant(
            '(oa{sv})', (session, {'handle_token': GLib.Variant('s', token)})), listed)

    def unbound(self):
        """GNOME: why wanted keys are not held, {id: reason}, while its dialog is open or was refused."""
        if not (gnome() and self.available and (self.sent is not None or self.held or (self.answered and self.error))):
            return {}
        return {row['id']: self.ASK_AGAIN for row in self.wanted or []
                if row.get('trigger') and portal_id(row) not in self.held}

    def reopen(self):
        # Closing the request and the session takes down a dialog still showing.
        if self.request:
            bus.call(PORTAL, self.request, 'org.freedesktop.portal.Request', 'Close', None, None,
                     Gio.DBusCallFlags.NONE, -1, None, None)
        self.request = self.sent = None
        self.pending = False
        # A held key's release would come from the closed session.
        for shortcut, token in self.active.items():
            self.event(shortcut, 'up', token)
        self.active.clear()
        old, self.session = self.session, None
        bus.call(PORTAL, old, 'org.freedesktop.portal.Session', 'Close', None, None,
                 Gio.DBusCallFlags.NONE, -1, None, None)
        self.open_session()

    def configure(self):
        """Open the desktop's shortcut settings for Superwhisper (portal
        version 2), where a change it would not take can be made."""
        if portal_version(self.INTERFACE) < 2:
            return
        bus.call(PORTAL, PORTAL_PATH, self.INTERFACE, 'ConfigureShortcuts',
                 GLib.Variant('(osa{sv})', (self.session, '', {})), None,
                 Gio.DBusCallFlags.NONE, -1, None, None)

    @staticmethod
    def descriptions(shortcuts):
        return {base_id(row[0]): row[1].get('trigger_description', '') for row in shortcuts}

    def activated(self, parameters):
        session, shortcut, _timestamp, _options = parameters
        shortcut = base_id(shortcut)
        # Paused, a key that still fires (one KDE's service could not clear)
        # belongs to the recorder, not to a dictation.
        if session != self.session or shortcut in self.active or self.paused is not None:
            return
        self.error = None
        if shortcut == 'cancel':
            self.event('cancel', 'down', 'cancel')
            return
        self.count += 1
        self.active[shortcut] = f'portal-{self.count}'
        self.event(shortcut, 'down', self.active[shortcut])

    def deactivated(self, parameters):
        session, shortcut, _timestamp, _options = parameters
        shortcut = base_id(shortcut)
        if session == self.session and shortcut in self.active:
            self.event(shortcut, 'up', self.active.pop(shortcut))

    def event(self, shortcut, edge, token):
        self.control.send({'version': 1, 'command': 'shortcut_event', 'id': shortcut,
                           'edge': edge, 'token': token})


def gnome():
    """GNOME, whose portal binds once per session, keeps a known shortcut's
    key, and discards ConfigureShortcuts from Superwhisper's dotless app ID."""
    return 'GNOME' in os.environ.get('XDG_CURRENT_DESKTOP', '').upper().split(':')


def portal_id(shortcut):
    """GNOME keeps the key it stored for an id and ignores a later preferred
    trigger, so each key is its own id ("toggle-CTRL-space"): a changed key is
    a new shortcut, which it asks about."""
    trigger = shortcut.get('trigger')
    return f"{shortcut['id']}-{trigger.replace('+', '-')}" if trigger and gnome() else shortcut['id']


def base_id(portal_shortcut):
    return portal_shortcut.partition('-')[0]


def same_key(trigger, description):
    """A portal trigger ("CTRL+ALT+k") and the desktop's description of a
    shortcut ("Ctrl+Alt+K" on Plasma, "Press <Control><Alt>k" on GNOME) name
    the same keys."""
    aliases = {'control': 'ctrl', 'primary': 'ctrl', 'logo': 'meta', 'super': 'meta', 'esc': 'escape'}
    def keys(text):
        text = text.strip()
        if '<' in text:
            # GNOME: "Press " (translated) and then GTK accelerator syntax.
            text = text[text.index('<'):].replace('>', '+').replace('<', '')
        elif ' ' in text:
            text = text.split()[-1]
        return sorted(aliases.get(part, part) for part in text.lower().split('+') if part)
    return bool(description) and keys(trigger) == keys(description)


# Qt's key codes, which KDE's shortcut service stores, for the portal's trigger
# names: modifiers, then XKB key names (letters and digits are their own code).
QT_MODIFIERS = {'SHIFT': 0x02000000, 'CTRL': 0x04000000, 'ALT': 0x08000000, 'LOGO': 0x10000000}
QT_KEYS = {**{f'F{n}': 0x01000030 + n - 1 for n in range(1, 36)}, 'space': 0x20, 'exclam': 0x21, 'apostrophe': 0x27, 'comma': 0x2c, 'minus': 0x2d,
           'period': 0x2e, 'slash': 0x2f, 'semicolon': 0x3b, 'equal': 0x3d, 'bracketleft': 0x5b,
           'backslash': 0x5c, 'bracketright': 0x5d, 'grave': 0x60,
           'Escape': 0x01000000, 'Tab': 0x01000001, 'BackSpace': 0x01000003, 'Return': 0x01000004,
           'KP_Enter': 0x01000005, 'Insert': 0x01000006, 'Delete': 0x01000007, 'Pause': 0x01000008,
           'Print': 0x01000009, 'Home': 0x01000010, 'End': 0x01000011, 'Left': 0x01000012,
           'Up': 0x01000013, 'Right': 0x01000014, 'Down': 0x01000015, 'Prior': 0x01000016,
           'Page_Up': 0x01000016, 'Next': 0x01000017, 'Page_Down': 0x01000017}


def spelled(trigger):
    """A portal trigger as Plasma names it: "CTRL+ALT+k" is "Ctrl+Alt+K"."""
    names = {'CTRL': 'Ctrl', 'ALT': 'Alt', 'SHIFT': 'Shift', 'LOGO': 'Meta'}
    *modifiers, key = trigger.split('+')
    key = key.upper() if len(key) == 1 else key[:1].upper() + key[1:]
    return '+'.join([names.get(m, m) for m in modifiers] + [key])


def qt_text(code):
    """A Qt key code as Plasma spells it ("Ctrl+Space"); empty for one not known here."""
    key = code & ~sum(QT_MODIFIERS.values())
    name = next((n for n, c in QT_KEYS.items() if c == key), None)
    name = name.capitalize() if name and name.islower() else name or (chr(key).upper() if 0x20 < key < 0x7f else '')
    mods = [label for label, bit in (('Meta', 0x10000000), ('Ctrl', 0x04000000), ('Alt', 0x08000000), ('Shift', 0x02000000)) if code & bit]
    return '+'.join(mods + [name]) if name else ''


def qt_key(trigger):
    """A portal trigger ("CTRL+ALT+k") as one Qt key code, or None for a key
    this does not know."""
    *modifiers, name = trigger.split('+')
    if not name or any(part not in QT_MODIFIERS for part in modifiers):
        return None
    code = sum(QT_MODIFIERS[part] for part in set(modifiers))
    if len(name) == 1 and name.isascii() and name.isalnum():
        return code | ord(name.upper())
    if name[:1] == 'F' and name[1:].isdigit() and 1 <= int(name[1:]) <= 35:
        return code | (0x0100002f + int(name[1:]))
    return code | QT_KEYS[name] if name in QT_KEYS else None


class Keyboard:
    """RemoteDesktop session for the paste keystroke and, where offered, the
    clipboard. Permission is asked once and restored from a saved token.

    The session opens on the first dictation (prepare), not when the helper
    starts: the desktop's permission dialog then appears while the user is
    dictating, where it makes sense, rather than unexplained at install, and
    Plasma's "remote control session started" notice is not raised by every
    service start that never pastes."""
    INTERFACE = 'org.freedesktop.portal.RemoteDesktop'
    CLIPBOARD = 'org.freedesktop.portal.Clipboard'

    def __init__(self):
        self.state = 'unavailable' if portal_version(self.INTERFACE) == 0 else 'idle'
        self.clipboard = False
        self.session = None
        self.error = None
        self.text = b''
        self.closed_signal = 0
        self.token_file = config_dir() / 'desktop-portal.json'
        if self.state == 'unavailable':
            return
        self.wants_clipboard = portal_version(self.CLIPBOARD) > 0
        if self.wants_clipboard:
            portal_signal(self.CLIPBOARD, 'SelectionTransfer', self.transfer)

    def prepare(self):
        """Open the session if it is not open or opening; cheap otherwise."""
        if self.state != 'idle':
            return
        self.state = 'starting'
        portal_request(self.INTERFACE, 'CreateSession', lambda token: GLib.Variant('(a{sv})', ({
            'handle_token': GLib.Variant('s', token),
            'session_handle_token': GLib.Variant('s', handle_token()),
        },)), self.created)

    def fail(self, step='', code=None):
        self.state = 'failed'
        self.error = f'{step} response {code}' if step else None

    def closed(self):
        """The session ended (or stopped answering): back to idle, so the next
        prepare opens a new one. A refused permission stays failed, so the
        dialog is not raised again on every dictation."""
        if self.closed_signal:
            bus.signal_unsubscribe(self.closed_signal)
            self.closed_signal = 0
        if self.state in ('starting', 'ready'):
            self.state = 'idle'
        self.session = None
        self.clipboard = False

    def created(self, code, results):
        if code != 0:
            return self.fail('CreateSession', code)
        self.session = results['session_handle']
        # GNOME's remote-control indicator has a Stop button, and the desktop
        # can end the session in other ways. Opened again on the next
        # dictation, from the saved token, so pasting keeps working.
        self.closed_signal = bus.signal_subscribe(
            PORTAL, 'org.freedesktop.portal.Session', 'Closed', self.session, None,
            Gio.DBusSignalFlags.NONE, lambda *_args: self.closed())
        options = {'types': GLib.Variant('u', KEYBOARD),
                   'persist_mode': GLib.Variant('u', PERSIST_UNTIL_REVOKED)}
        try:
            saved = json.loads(self.token_file.read_text()).get('restore_token')
            if saved:
                options['restore_token'] = GLib.Variant('s', saved)
        except (OSError, ValueError, AttributeError):
            pass
        portal_request(self.INTERFACE, 'SelectDevices', lambda token: GLib.Variant(
            '(oa{sv})', (self.session, dict(options, handle_token=GLib.Variant('s', token)))),
            self.selected)

    def selected(self, code, _results):
        if code != 0:
            return self.fail('SelectDevices', code)
        if self.wants_clipboard:
            try:
                bus.call_sync(PORTAL, PORTAL_PATH, self.CLIPBOARD, 'RequestClipboard',
                              GLib.Variant('(oa{sv})', (self.session, {})),
                              None, Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                self.wants_clipboard = False
        portal_request(self.INTERFACE, 'Start', lambda token: GLib.Variant(
            '(osa{sv})', (self.session, '', {'handle_token': GLib.Variant('s', token)})),
            self.started)

    def started(self, code, results):
        if code != 0 or not int(results.get('devices', 0)) & KEYBOARD:
            return self.fail('Start', code)
        self.state = 'ready'
        self.clipboard = self.wants_clipboard and bool(results.get('clipboard_enabled', False))
        if results.get('restore_token'):
            try:
                self.token_file.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.token_file.with_suffix('.tmp')
                temporary.write_text(json.dumps({'restore_token': results['restore_token']}))
                temporary.chmod(0o600)
                temporary.replace(self.token_file)
            except OSError:
                pass

    def set_clipboard(self, text):
        if self.state != 'ready' or not self.clipboard:
            return False
        self.text = text.encode()
        try:
            bus.call_sync(PORTAL, PORTAL_PATH, self.CLIPBOARD, 'SetSelection',
                          GLib.Variant('(oa{sv})', (self.session, {
                              'mime_types': GLib.Variant('as', ['text/plain;charset=utf-8', 'text/plain'])})),
                          None, Gio.DBusCallFlags.NONE, 2000, None)
            return True
        except GLib.Error:
            return False

    def transfer(self, parameters):
        session, _mime, transfer = parameters
        if session != self.session:
            return
        success = False
        try:
            reply, fds = bus.call_with_unix_fd_list_sync(
                PORTAL, PORTAL_PATH, self.CLIPBOARD, 'SelectionWrite',
                GLib.Variant('(ou)', (self.session, transfer)), None,
                Gio.DBusCallFlags.NONE, 2000, None, None)
            fd = fds.get(reply.unpack()[0])
            try:
                view = memoryview(self.text)
                while view:
                    view = view[os.write(fd, view):]
                success = True
            finally:
                os.close(fd)
        except (GLib.Error, OSError):
            pass
        try:
            bus.call_sync(PORTAL, PORTAL_PATH, self.CLIPBOARD, 'SelectionWriteDone',
                          GLib.Variant('(oub)', (self.session, transfer, success)),
                          None, Gio.DBusCallFlags.NONE, 2000, None)
        except GLib.Error:
            pass

    def paste(self, chord):
        if self.state != 'ready':
            return False
        keys = CHORDS.get(chord, CHORDS['ctrl+v'])
        events = [(k, 0) for k in RELEASE] + [(k, 1) for k in keys] + [(k, 0) for k in reversed(keys)]
        try:
            for keysym, state in events:
                bus.call_sync(PORTAL, PORTAL_PATH, self.INTERFACE, 'NotifyKeyboardKeysym',
                              GLib.Variant('(oa{sv}iu)', (self.session, {}, keysym, state)),
                              None, Gio.DBusCallFlags.NONE, 1000, None)
            return True
        except GLib.Error:
            self.closed()
            return False


class ShellPaste:
    """GNOME only: Superwhisper's GNOME Shell extension sets the clipboard and
    sends the paste chord from inside the shell. No RemoteDesktop session is
    opened then, so GNOME shows no remote-control indicator and asks for no
    permission. Without the extension (disabled, or not loaded until the next
    login after an install) the portal does it, as before."""
    NAME = 'org.gnome.Shell'
    PATH = '/com/superwhisper/Paste'
    INTERFACE = 'com.superwhisper.Paste'

    def available(self):
        if not gnome():
            return False
        try:
            bus.call_sync(self.NAME, self.PATH, 'org.freedesktop.DBus.Properties', 'Get',
                          GLib.Variant('(ss)', (self.INTERFACE, 'Version')), None,
                          Gio.DBusCallFlags.NO_AUTO_START, 1000, None)
            return True
        except GLib.Error:
            return False

    def call(self, method, argument):
        if not gnome():
            return False
        try:
            return bus.call_sync(self.NAME, self.PATH, self.INTERFACE, method, GLib.Variant('(s)', (argument,)),
                                 GLib.VariantType('(b)'), Gio.DBusCallFlags.NO_AUTO_START, 2000,
                                 None).unpack()[0]
        except GLib.Error:
            return False

    def set_clipboard(self, text):
        return self.call('SetClipboard', text)

    def paste(self, chord):
        return self.call('SendChord', chord)


def accessibility_bus():
    """True when the AT-SPI bus accepts connections (asking may start it)."""
    try:
        session = Gio.bus_get_sync(Gio.BusType.SESSION)
        address = session.call_sync('org.a11y.Bus', '/org/a11y/bus', 'org.a11y.Bus', 'GetAddress',
                                    None, GLib.VariantType('(s)'), Gio.DBusCallFlags.NONE,
                                    2000, None).unpack()[0]
        Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None).close_sync(None)
        return True
    except GLib.Error:
        return False


class Focus:
    """Tracks the active window through AT-SPI events, so a query answers from
    memory instead of walking accessibility trees on the delivery path."""

    def __init__(self):
        self.available = False
        self.window = None
        self.terminal = False
        # Atspi.init() aborts the process when the accessibility bus is down.
        if Atspi is None or not accessibility_bus():
            return
        try:
            Atspi.init()
            Atspi.set_timeout(250, 1000)
            self.listeners = []
            for event, callback in [('window:activate', self.activate),
                                    ('object:state-changed:focused', self.focused)]:
                listener = Atspi.EventListener.new(callback)
                listener.register(event)
                self.listeners.append(listener)
            self.available = True
        except GLib.Error:
            pass

    def activate(self, event):
        try:
            app = event.source.get_application()
            if app and app.get_name() in SHELLS:
                return
        except GLib.Error:
            return
        self.window = event.source
        self.terminal = False

    def focused(self, event):
        if event.detail1:
            try:
                self.terminal = event.source.get_role() == Atspi.Role.TERMINAL
            except GLib.Error:
                self.terminal = False

    def scan(self):
        desktop = Atspi.get_desktop(0)
        for i in range(desktop.get_child_count()):
            app = desktop.get_child_at_index(i)
            if not app or app.get_name() in SHELLS:
                continue
            for j in range(min(app.get_child_count(), 50)):
                window = app.get_child_at_index(j)
                if window and window.get_state_set().contains(Atspi.StateType.ACTIVE):
                    return window
        return None

    def query(self):
        if not self.available:
            return {}
        try:
            if self.window is None or not self.window.get_state_set().contains(Atspi.StateType.ACTIVE):
                self.window, self.terminal = self.scan(), False
            if self.window is None:
                return {}
            app = self.window.get_application()
            name = (app.get_name() if app else '') or ''
            return {'pid': app.get_process_id() if app else None, 'app': name,
                    'terminal': self.terminal or any(t in name.lower() for t in TERMINALS)}
        except GLib.Error:
            self.window = None
            return {}


KWIN = 'org.kde.KWin'
KWIN_FOCUS_PATH = '/com/superwhisper/KWinFocus'
KWIN_FOCUS_INTERFACE = 'com.superwhisper.KWinFocus'
KWIN_FOCUS_XML = f'''<node><interface name="{KWIN_FOCUS_INTERFACE}">
  <method name="Activated"><arg type="s"/><arg type="s"/><arg type="s"/></method>
</interface></node>'''
# Strings only, so the PID does not depend on how callDBus converts numbers.
KWIN_FOCUS_SCRIPT = '''function report(w) {
  if (w && w.specialWindow) return;
  // No active window (the last one closed): report none, so a closed
  // window's class does not choose the paste key for the next app.
  callDBus("%s", "%s", "%s", "Activated",
           String(w && w.resourceClass || ""), String(w && w.resourceName || ""), String(w && w.pid || 0));
}
(workspace.windowActivated || workspace.clientActivated).connect(report);
report(workspace.activeWindow !== undefined ? workspace.activeWindow : workspace.activeClient);
'''


class KWinFocus:
    """Tracks the active window through a KWin script on KDE Plasma. KWin knows
    every window's class and PID, including terminals that AT-SPI never sees
    (Alacritty) or names "Unnamed" (Ghostty), so its answer comes first."""

    def __init__(self):
        self.available = False
        self.window = None
        desktops = os.environ.get('XDG_CURRENT_DESKTOP', '').split(':')
        if not any(d.upper() == 'KDE' for d in desktops):
            return
        # The release and development services can run side by side; each
        # replaces only its own script, including one a crashed helper left.
        self.plugin = f'superwhisper-focus-{runtime_dir().name}'
        try:
            node = Gio.DBusNodeInfo.new_for_xml(KWIN_FOCUS_XML)
            register = getattr(bus, 'register_object_with_closures2', None) or bus.register_object
            register(KWIN_FOCUS_PATH, node.interfaces[0], self.activated, None, None)
            script = runtime_dir() / 'kwin-focus.js'
            script.write_text(KWIN_FOCUS_SCRIPT % (bus.get_unique_name(), KWIN_FOCUS_PATH,
                                                   KWIN_FOCUS_INTERFACE))
            self.unload()
            loaded = self.scripting('loadScript', GLib.Variant('(ss)', (str(script), self.plugin)), '(i)')
            if loaded[0] < 0:
                return
            # Plasma 6 and Plasma 5 publish the loaded script at different paths.
            for path in (f'/Scripting/Script{loaded[0]}', f'/{loaded[0]}'):
                try:
                    bus.call_sync(KWIN, path, 'org.kde.kwin.Script', 'run', None, None,
                                  Gio.DBusCallFlags.NONE, 2000, None)
                    self.available = True
                    return
                except GLib.Error:
                    continue
        except (GLib.Error, OSError):
            pass

    def scripting(self, method, parameters, reply):
        return bus.call_sync(KWIN, '/Scripting', 'org.kde.kwin.Scripting', method, parameters,
                             GLib.VariantType(reply), Gio.DBusCallFlags.NONE, 2000, None).unpack()

    def unload(self):
        try:
            self.scripting('unloadScript', GLib.Variant('(s)', (self.plugin,)), '(b)')
        except GLib.Error:
            pass

    def activated(self, _connection, sender, _path, _interface, _method, parameters, invocation):
        # Only KWin may report focus; any other client on the bus could call.
        try:
            owner = bus.call_sync('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                                  'GetNameOwner', GLib.Variant('(s)', (KWIN,)), GLib.VariantType('(s)'),
                                  Gio.DBusCallFlags.NONE, 1000, None).unpack()[0]
        except GLib.Error:
            owner = None
        if sender == owner:
            resource_class, resource_name, pid = parameters.unpack()
            if resource_class not in SHELLS and resource_name not in SHELLS:
                self.window = {'class': resource_class, 'name': resource_name,
                               'pid': int(pid) if pid.isdigit() else 0}
        invocation.return_value(None)

    def query(self):
        # The daemon classifies the class itself, as it does Hyprland's, so
        # there is no terminal role to report.
        if not self.available or not self.window or not self.window['pid']:
            return {}
        return {'pid': self.window['pid'], 'app': self.window['class']}


def handle(request):
    command = request.get('command')
    if command == 'status':
        return {'shortcuts': bool(shortcuts.route), 'shortcuts_route': shortcuts.route,
                'shortcuts_unavailable': {**shortcuts.taken, **shortcuts.unbound(), **({'hold': shortcuts.hold_reason} if shortcuts.hold_reason else {})},
                'shortcuts_session': bool(shortcuts.session),
                'shortcuts_error': shortcuts.error, 'triggers': shortcuts.shown(),
                'shortcuts_answered': shortcuts.answered or bool(shortcuts.unbound()),
                'paused': shortcuts.paused is not None,
                'keyboard': keyboard.state, 'keyboard_error': keyboard.error,
                'clipboard': keyboard.clipboard, 'shell': shell.available(), 'accessibility': focus.available, 'kwin': kwin.available,
                'registry_error': registry_error}
    if command == 'focus':
        # Asked when a recording starts: open the paste session while the
        # user speaks, so it is ready by the time the text is.
        if not shell.available():
            keyboard.prepare()
        return kwin.query() or focus.query()
    if command == 'clipboard':
        if shell.set_clipboard(request['text']):
            return {'set': True, 'via': 'shell'}
        keyboard.prepare()
        return {'set': keyboard.set_clipboard(request['text'])}
    if command == 'paste':
        chord = request.get('chord') or ('ctrl+shift+v' if request.get('terminal') else 'ctrl+v')
        if shell.paste(chord):
            return {'sent': True, 'via': 'shell'}
        keyboard.prepare()
        return {'sent': keyboard.paste(chord)}
    if command == 'bind':
        if request.get('previous') is not None:
            shortcuts.assumed = request['previous']
        shortcuts.bind(request['shortcuts'])
        return {'bound': bool(shortcuts.route)}
    if command == 'cancellable':
        shortcuts.cancellable(bool(request.get('active')))
        return {'cancellable': shortcuts.cancelling}
    if command == 'pause':
        if shortcuts.custom:
            shortcuts.pause_custom(bool(request.get('paused')))
        elif shortcuts.available:
            shortcuts.pause(bool(request.get('paused')))
        return {'paused': shortcuts.paused is not None}
    return {'error': 'Unknown desktop request'}


pending = b''


def stdin_ready(fd, _condition):
    # Raw reads: a buffered readline could hold a second request that the
    # watch would never report as readable.
    global pending
    data = os.read(fd, 65536)
    if not data:
        loop.quit()
        return False
    pending += data
    while b'\n' in pending:
        line, pending = pending.split(b'\n', 1)
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            reply = handle(request)
        except (ValueError, KeyError, TypeError) as error:
            request, reply = {}, {'error': f'Invalid desktop request: {error}'}
        reply['id'] = request.get('id')
        print(json.dumps(reply), flush=True)
    return True


def main():
    global bus, sender, shortcuts, keyboard, shell, focus, kwin, loop
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    sender = bus.get_unique_name()[1:].replace('.', '_')
    # Host apps identify themselves before their first portal call; older
    # portal versions lack the registry, and the call then fails harmlessly.
    global registry_error
    try:
        bus.call_sync(PORTAL, PORTAL_PATH, 'org.freedesktop.host.portal.Registry', 'Register',
                      GLib.Variant('(sa{sv})', (APP_ID, {})), None, Gio.DBusCallFlags.NONE, 2000, None)
    except GLib.Error as error:
        registry_error = error.message
    shortcuts = Shortcuts(Control())
    keyboard = Keyboard()
    shell = ShellPaste()
    focus = Focus()
    kwin = KWinFocus()
    print(json.dumps({'ready': True, 'shortcuts': bool(shortcuts.route),
                      'keyboard': keyboard.state != 'unavailable', 'accessibility': focus.available,
                      'kwin': kwin.available}),
          flush=True)
    loop = GLib.MainLoop()
    channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
    GLib.io_add_watch(channel, GLib.PRIORITY_DEFAULT,
                      GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                      lambda _channel, condition: stdin_ready(sys.stdin.fileno(), condition))
    loop.run()
    shortcuts.cancellable(False)
    if kwin.available:
        kwin.unload()


def release():
    """ExecStopPost: clear Plasma's Escape cancel key a killed helper left."""
    global bus
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    held = Shortcuts.__new__(Shortcuts)
    held.triggers = {}
    held.clear_stale_escape()


if __name__ == '__main__':
    release() if sys.argv[1:] == ['release'] else main()
