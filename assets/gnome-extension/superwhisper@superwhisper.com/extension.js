// Superwhisper in GNOME Shell: the recording pill, a top-bar menu and paste.
//
// GNOME gives applications neither a layer-shell overlay nor a tray, so this
// extension draws both inside the shell. Nothing is decided here: the pill
// follows com.superwhisper.Indicator, which the indicator process publishes,
// and the menu is the indicator's own StatusNotifierItem and DBusMenu.
//
// It also pastes a dictation. Otherwise that takes a RemoteDesktop portal
// session, which GNOME shows as a remote-control indicator for as long as it
// is open; stopping it there broke pasting.
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {ACTIVE_SIZE, READY_SIZE, Wave} from './wave.js';

const INDICATOR = 'com.superwhisper.Indicator';
const INDICATOR_PATH = '/com/superwhisper/Indicator';
const INDICATOR_VERSION = 1;
// Owned while the overlay exists: the indicator then stops showing recording
// as a notification.
const SHELL_OVERLAY = 'com.superwhisper.ShellOverlay';
const WATCHER = 'org.kde.StatusNotifierWatcher';
const ITEM = 'org.kde.StatusNotifierItem';
const MENU = 'com.canonical.dbusmenu';
const PROPERTIES = 'org.freedesktop.DBus.Properties';
const HOLD_PATH = '/com/superwhisper/Hold';
const HOLD_XML = `<node>
  <interface name="com.superwhisper.Hold">
    <method name="Bind">
      <arg type="s" direction="in" name="accelerator"/>
      <arg type="u" direction="in" name="modifiers"/>
      <arg type="b" direction="out" name="bound"/>
    </method>
    <method name="SetCancel">
      <arg type="s" direction="in" name="accelerator"/>
      <arg type="b" direction="out" name="set"/>
    </method>
    <signal name="Activated"/>
    <signal name="Deactivated"/>
    <signal name="Cancel"/>
    <property name="Version" type="u" access="read"/>
    <property name="BindError" type="s" access="read"/>
  </interface>
</node>`;
const HOLD_POLL_MS = 20;
const HOLD_LIMIT_S = 600;
const PASTE_PATH = '/com/superwhisper/Paste';
const PASTE_XML = `<node>
  <interface name="com.superwhisper.Paste">
    <method name="SetClipboard">
      <arg type="s" direction="in" name="text"/>
      <arg type="b" direction="out" name="set"/>
    </method>
    <method name="SendChord">
      <arg type="s" direction="in" name="chord"/>
      <arg type="b" direction="out" name="sent"/>
    </method>
    <property name="Version" type="u" access="read"/>
  </interface>
</node>`;
// The desktop helper's paste chords, as desktop_portal.py sends them through
// the portal: Alt, Super and Shift still held from the shortcut are released
// first, so they cannot join the chord.
const RELEASE = [Clutter.KEY_Alt_L, Clutter.KEY_Alt_R, Clutter.KEY_Super_L, Clutter.KEY_Super_R,
    Clutter.KEY_Shift_L, Clutter.KEY_Shift_R];
const CHORDS = {
    'ctrl+v': [Clutter.KEY_Control_L, Clutter.KEY_v],
    'shift+insert': [Clutter.KEY_Shift_L, Clutter.KEY_Insert],
    'ctrl+shift+v': [Clutter.KEY_Control_L, Clutter.KEY_Shift_L, Clutter.KEY_v],
};
// The daemon's phases from recording to delivery. A paste is taken once the
// recording has ended (DELIVERING), or this many seconds after the last one.
const DICTATING = new Set(['recording', 'warming', 'stopping', 'transcribing', 'vocabulary', 'cleaning',
    'delivering']);
// Escape is grabbed in these phases only, and goes back to the focused window after.
const CANCELLABLE = new Set(['recording', 'stopping', 'transcribing', 'vocabulary', 'cleaning']);
const DELIVERING = new Set(['stopping', 'transcribing', 'vocabulary', 'cleaning', 'delivering']);
const PASTE_GRACE_S = 10;

// As the indicator's pill: 40 px above the bottom, fading in over 80 ms and
// out over 100 ms while it travels 10 px.
const BOTTOM_MARGIN = 40;
const TRAVEL = 10;
const FADE_IN_MS = 80;
const FADE_OUT_MS = 100;

const now = () => GLib.get_monotonic_time() / 1e6;

function call(owner, path, iface, method, args, replyType, done) {
    Gio.DBus.session.call(owner, path, iface, method, args, replyType ? new GLib.VariantType(replyType) : null,
        Gio.DBusCallFlags.NO_AUTO_START, 2000, null, (connection, result) => {
            let reply = null;
            try {
                reply = connection.call_finish(result);
            } catch (error) {
                if (!error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                    console.debug(`Superwhisper: ${iface}.${method}: ${error.message}`);
            }
            done?.(reply);
        });
}

/** The pill, above every window, never focused and passing clicks through. */
class Overlay {
    constructor() {
        this._wave = new Wave();
        this._shown = false;
        this._area = new St.DrawingArea({
            name: 'superwhisper-pill',
            reactive: false,
            can_focus: false,
            track_hover: false,
            width: ACTIVE_SIZE[0],
            height: ACTIVE_SIZE[1],
            opacity: 0,
            visible: false,
        });
        this._area.connect('repaint', area => {
            const cr = area.get_context();
            const [width, height] = area.get_surface_size();
            this._wave.draw(cr, width, height);
            cr.$dispose();
        });
        // Not reactive, so clicks reach the windows below. GNOME 50 removed
        // the X11-only affectsInputRegion parameter and rejects it.
        Main.layoutManager.addTopChrome(this._area, {affectsStruts: false, trackFullscreen: false});
        this._timeline = new Clutter.Timeline({actor: this._area, duration: 1000, repeat_count: -1});
        this._timeline.connect('new-frame', () => {
            this._wave.animate(now());
            this._area.queue_repaint();
        });
    }

    theme(state) {
        if (state.Background && state.Border && state.Accent) {
            this._wave.theme(state.Background, state.Border, state.Accent);
            this._area.queue_repaint();
        }
    }

    apply(state) {
        const visible = state.Visible === true;
        const active = this._wave.update({
            visible,
            mode: state.Mode ?? 'ready',
            waveform: state.Waveform,
            level: state.Level ?? -1,
            bass: state.Bass ?? -1,
        });
        // The size follows only a shown state: shrinking a fading pill to the
        // ready bar's size is the artifact the indicator avoids too.
        if (visible) {
            const [width, height] = active ? ACTIVE_SIZE : READY_SIZE;
            if (this._area.width !== width || this._area.height !== height) {
                this._area.set_size(width, height);
                if (this._area.visible)
                    this._place();
            }
        }
        if (active && !this._timeline.is_playing())
            this._timeline.start();
        else if (!active)
            this._timeline.stop();
        this._area.accessible_name = state.Title ?? 'Superwhisper';
        if (visible !== this._shown) {
            this._shown = visible;
            if (visible)
                this._fadeIn();
            else
                this._fadeOut();
        }
        if (visible)
            this._area.queue_repaint();
    }

    hide() {
        this.apply({Visible: false});
    }

    /** Bottom centre of the focused window's monitor, above any bottom panel. */
    _place() {
        const index = global.display.focus_window?.get_monitor() ?? Main.layoutManager.primaryIndex;
        const area = Main.layoutManager.getWorkAreaForMonitor(index < 0 ? Main.layoutManager.primaryIndex : index);
        if (!area)
            return;
        const [width, height] = this._area.get_size();
        this._area.set_position(Math.floor(area.x + (area.width - width) / 2),
            Math.floor(area.y + area.height - BOTTOM_MARGIN - height));
    }

    _fadeIn() {
        this._area.remove_all_transitions();
        if (!this._area.visible) {
            this._place();
            this._area.translation_y = TRAVEL;
            this._area.show();
        }
        this._area.ease({
            opacity: 255,
            translation_y: 0,
            duration: FADE_IN_MS,
            mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
        });
    }

    _fadeOut() {
        this._area.remove_all_transitions();
        this._area.ease({
            opacity: 0,
            translation_y: TRAVEL,
            duration: FADE_OUT_MS,
            mode: Clutter.AnimationMode.EASE_OUT_CUBIC,
            onComplete: () => {
                if (!this._shown)
                    this._area.hide();
            },
        });
    }

    destroy() {
        this._timeline.stop();
        this._timeline = null;
        this._area.remove_all_transitions();
        Main.layoutManager.removeChrome(this._area);
        this._area.destroy();
    }
}

/** dbusmenu labels mark mnemonics with underscores. */
function label(props) {
    return (props.label ?? '').replace(/__/g, '\u0000').replace(/_/g, '').replace(/\u0000/g, '_');
}

function shape(children) {
    return children.map(([id, props, kids]) => `${id}:${props.type ?? ''}:${props['children-display'] ?? ''}(${shape(kids)})`).join();
}

/** The indicator's StatusNotifierItem and DBusMenu as a top-bar button. */
class TrayButton {
    constructor(uuid, owner, fallbackIcon) {
        this.owner = owner;
        this._fallbackIcon = fallbackIcon;
        this._items = new Map();
        this._shape = null;
        this._button = new PanelMenu.Button(0.5, 'Superwhisper', false);
        this._icon = new St.Icon({style_class: 'system-status-icon', gicon: fallbackIcon});
        this._button.add_child(this._icon);
        this._button.menu.connect('open-state-changed', (_menu, open) => {
            // The indicator rereads its settings; LayoutUpdated follows.
            if (open)
                call(this.owner, '/Menu', MENU, 'AboutToShow', new GLib.Variant('(i)', [0]), '(b)');
        });
        Main.panel.addToStatusArea(uuid, this._button);
        const bus = Gio.DBus.session;
        this._signals = [
            bus.signal_subscribe(owner, ITEM, 'NewIcon', '/StatusNotifierItem', null, Gio.DBusSignalFlags.NONE,
                () => this._loadIcon()),
            bus.signal_subscribe(owner, MENU, 'LayoutUpdated', '/Menu', null, Gio.DBusSignalFlags.NONE,
                () => this._loadMenu()),
            bus.signal_subscribe(owner, MENU, 'ItemsPropertiesUpdated', '/Menu', null, Gio.DBusSignalFlags.NONE,
                () => this._loadMenu()),
        ];
        this._loadIcon();
        this._loadMenu();
    }

    get button() {
        return this._button;
    }

    /** IconName is the current animation frame's SVG, chosen for a dark panel. */
    _loadIcon() {
        call(this.owner, '/StatusNotifierItem', PROPERTIES, 'Get', new GLib.Variant('(ss)', [ITEM, 'IconName']), '(v)', reply => {
            if (!this._button)
                return;
            const path = reply?.deepUnpack()[0].deepUnpack();
            const icon = path?.startsWith('/') ? Gio.FileIcon.new(Gio.File.new_for_path(path)) : this._fallbackIcon;
            if (!this._icon.gicon?.equal(icon))
                this._icon.gicon = icon;
        });
    }

    _loadMenu() {
        call(this.owner, '/Menu', MENU, 'GetLayout', new GLib.Variant('(iias)', [0, -1, []]), '(u(ia{sv}av))', reply => {
            if (!this._button || !reply)
                return;
            const [, [, , children]] = reply.recursiveUnpack();
            const next = shape(children);
            // Rebuilding an open menu would close the submenu being used;
            // labels and radio marks change in place while the shape holds.
            if (next === this._shape) {
                this._refresh(children);
                return;
            }
            this._shape = next;
            this._items.clear();
            this._button.menu.removeAll();
            this._build(this._button.menu, children);
        });
    }

    _build(menu, children) {
        for (const [id, props, kids] of children) {
            let item;
            if (props.type === 'separator') {
                item = new PopupMenu.PopupSeparatorMenuItem();
            } else if (props['children-display'] === 'submenu') {
                item = new PopupMenu.PopupSubMenuMenuItem(label(props));
                this._build(item.menu, kids);
            } else {
                item = new PopupMenu.PopupMenuItem(label(props));
                item.connect('activate', () => this._clicked(id));
            }
            this._items.set(id, item);
            this._update(item, props);
            menu.addMenuItem(item);
        }
    }

    _refresh(children) {
        for (const [id, props, kids] of children) {
            const item = this._items.get(id);
            if (item)
                this._update(item, props);
            this._refresh(kids);
        }
    }

    _update(item, props) {
        item.visible = props.visible !== false;
        if (item instanceof PopupMenu.PopupSeparatorMenuItem)
            return;
        item.setSensitive(props.enabled !== false);
        if (item.label.text !== label(props))
            item.label.text = label(props);
        const selected = props['toggle-state'] === 1;
        if (props['toggle-type'] === 'radio')
            item.setOrnament(selected ? PopupMenu.Ornament.DOT : PopupMenu.Ornament.NO_DOT);
        else if (props['toggle-type'] === 'checkmark')
            item.setOrnament(selected ? PopupMenu.Ornament.CHECK : PopupMenu.Ornament.NONE);
    }

    _clicked(id) {
        call(this.owner, '/Menu', MENU, 'Event',
            new GLib.Variant('(isvu)', [id, 'clicked', new GLib.Variant('i', 0), global.get_current_time()]), null);
    }

    destroy() {
        for (const id of this._signals)
            Gio.DBus.session.signal_unsubscribe(id);
        this._signals = [];
        this._items.clear();
        this._button.destroy();
        this._button = null;
    }
}

/**
 * Sets the clipboard and sends the paste chord from inside the shell. Only a
 * paste is offered, not arbitrary keys, and only:
 * - to this install's desktop helper: the process must run the very file
 *   scripts/desktop_portal.py of the app the extension came with;
 * - after a recording has ended, while it is transcribed and delivered and
 *   for a few seconds after (the indicator's phase);
 * - as one pair per dictation: the chord goes to the clipboard text the same
 *   caller set, and only once;
 * - never while the screen is locked.
 * A program running as the user could still start the helper itself; this
 * keeps others from pasting through the shell outside a dictation, or into
 * one, but it is not a boundary against the user's own processes.
 */
class Paste {
    constructor(dir, delivering, recording) {
        this._dir = dir;
        this._delivering = delivering;
        this._recording = recording;
        this._text = '';
        this._owner = null;
        this._keyboard = null;
        this._object = Gio.DBusExportedObject.wrapJSObject(PASTE_XML, this);
        this._object.export(Gio.DBus.session, PASTE_PATH);
    }

    get Version() {
        return 1;
    }

    SetClipboardAsync([text], invocation) {
        this._authorized(invocation, () => {
            this._text = text;
            this._owner = invocation.get_sender();
            St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, text);
            return true;
        });
    }

    SendChordAsync([chord], invocation) {
        this._authorized(invocation, () => {
            const keys = CHORDS[chord];
            // Only the text this caller just set, and once.
            if (!keys || this._owner !== invocation.get_sender())
                return false;
            const text = this._text;
            this._owner = null;
            this._text = '';
            // Terminals paste Shift+Insert from the primary selection.
            if (chord === 'shift+insert')
                St.Clipboard.get_default().set_text(St.ClipboardType.PRIMARY, text);
            // The stage's context on current GNOME; the default backend
            // before it (removed in GNOME 51).
            const context = global.stage.get_context?.() ?? global.stage.context;
            const backend = context?.get_backend?.() ?? Clutter.get_default_backend();
            this._keyboard ??= backend.get_default_seat()
                .create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
            const send = (keyval, state) =>
                this._keyboard.notify_keyval(GLib.get_monotonic_time(), keyval, state);
            RELEASE.forEach(key => send(key, Clutter.KeyState.RELEASED));
            keys.forEach(key => send(key, Clutter.KeyState.PRESSED));
            [...keys].reverse().forEach(key => send(key, Clutter.KeyState.RELEASED));
            return true;
        });
    }

    _refusal() {
        if (!this._object)
            return 'The extension is disabled';
        if (Main.sessionMode.isLocked)
            return 'The screen is locked';
        if (!this._delivering())
            return 'No dictation is being delivered';
        return null;
    }

    _authorized(invocation, action, waited = 0) {
        const early = this._refusal();
        // The indicator's phase can trail the daemon's by a frame or two: a
        // paste right after a fast transcription may still see "recording".
        if (early && this._object && this._recording() && waited < 500) {
            GLib.timeout_add(GLib.PRIORITY_DEFAULT, 50, () => {
                this._authorized(invocation, action, waited + 50);
                return GLib.SOURCE_REMOVE;
            });
            return;
        }
        if (early) {
            invocation.return_dbus_error('com.superwhisper.Paste.Denied', early);
            return;
        }
        call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
            'GetConnectionUnixProcessID', new GLib.Variant('(s)', [invocation.get_sender()]), '(u)', reply => {
                const refusal = !reply || !runsHelper(reply.deepUnpack()[0], this._dir)
                    ? 'Only Superwhisper\'s desktop helper may paste' : this._refusal();
                if (refusal) {
                    invocation.return_dbus_error('com.superwhisper.Paste.Denied', refusal);
                    return;
                }
                // Always answered, so the helper falls back to the portal at
                // once rather than after its timeout.
                try {
                    invocation.return_value(new GLib.Variant('(b)', [action()]));
                } catch (error) {
                    console.error(`Superwhisper: paste: ${error.message}`);
                    invocation.return_dbus_error('com.superwhisper.Paste.Failed', error.message);
                }
            });
    }

    destroy() {
        this._object.unexport();
        this._object = null;
        this._keyboard = null;
        this._text = '';
        this._owner = null;
    }
}

/** The file's identity, following links; null when it cannot be read. */
function identity(file) {
    try {
        return file.query_info('id::file', Gio.FileQueryInfoFlags.NONE, null).get_attribute_string('id::file');
    } catch {
        return null;
    }
}

/**
 * Whether a process runs this install's desktop helper, as the daemon starts
 * it: a Python interpreter whose script is the same file as
 * scripts/desktop_portal.py in the app the extension is linked from (the
 * installer links it to app/current/assets/gnome-extension).
 */
function runsHelper(pid, dir) {
    try {
        let app = dir;
        const target = dir.query_info('standard::symlink-target', Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null)
            .get_symlink_target();
        if (target)
            app = dir.get_parent().resolve_relative_path(target);
        const expected = identity(app.get_parent().get_parent().get_parent().resolve_relative_path(
            'scripts/desktop_portal.py'));
        if (!expected)
            return false;
        const exe = GLib.file_read_link(`/proc/${pid}/exe`);
        if (!/^python[0-9.]*$/.test(GLib.path_get_basename(exe)))
            return false;
        const [, bytes] = GLib.file_get_contents(`/proc/${pid}/cmdline`);
        const script = new TextDecoder().decode(bytes).split('\0')[1];
        return Boolean(script) &&
            identity(Gio.File.new_for_path(`/proc/${pid}/cwd`).resolve_relative_path(script)) === expected;
    } catch {
        return false;
    }
}

/**
 * Push to talk on GNOME before 48, whose Mutter has no accelerator-deactivated
 * (added in 47): the helper binds an accelerator and its modifier mask. With
 * modifiers, release is the moment they are no longer held. A bare key has no
 * modifier to poll, so a keyboard grab is held until its key-release arrives.
 *
 * It also grabs the cancel key (Escape) while a dictation can be cancelled: a
 * permanent global Escape would take it from every application.
 */
class Hold {
    constructor() {
        this._action = 0;
        this._mask = 0;
        this._keyval = 0;
        this._holding = false;
        this._timer = 0;
        this._pressedAt = 0;
        this._modal = null;
        this._bindError = '';
        this._cancelKey = '';
        this._cancelAction = 0;
        this._cancelling = false;
        this._cancelWatch = 0;
        this._bindWatch = 0;
        this._signal = global.display.connect('accelerator-activated', (_display, action) => {
            if (action === this._action)
                this._press();
            else if (action === this._cancelAction)
                this._object.emit_signal('Cancel', null);
        });
        this._object = Gio.DBusExportedObject.wrapJSObject(HOLD_XML, this);
        this._object.export(Gio.DBus.session, HOLD_PATH);
    }

    get Version() {
        return 2;
    }

    get BindError() {
        return this._bindError;
    }

    BindAsync([accelerator, modifiers], invocation) {
        this._ungrab();
        this._bindError = '';
        if (accelerator) {
            this._keyval = Clutter[`KEY_${accelerator.replace(/<[^>]*>/g, '')}`] ?? 0;
            this._mask = modifiers;
            // A bare key needs the keyboard grab, so it is tried now rather than at the first press.
            if (!modifiers && !this._keyval)
                this._bindError = `GNOME has no key named ${accelerator}`;
            else if (!modifiers && !this._grabKeys(true))
                this._bindError = 'GNOME Shell refused the extension a keyboard grab';
            else
                this._action = global.display.grab_accelerator(accelerator, Meta.KeyBindingFlags.IGNORE_AUTOREPEAT);
            // The Shell drops a grabbed key's event until its action mode allows it.
            if (this._action)
                Main.wm.allowKeybinding(Meta.external_binding_name_for_action(this._action), Shell.ActionMode.ALL);
            // Like the cancel key, the grab goes when the helper that set it does.
            this._bindWatch = Gio.bus_watch_name(Gio.BusType.SESSION, invocation.get_sender(),
                Gio.BusNameWatcherFlags.NONE, null, () => this._ungrab());
        }
        invocation.return_value(new GLib.Variant('(b)', [this._action !== Meta.KeyBindingFlags.NONE]));
    }

    SetCancelAsync([accelerator], invocation) {
        this._cancelOff();
        if (this._cancelWatch)
            Gio.bus_unwatch_name(this._cancelWatch);
        this._cancelKey = accelerator;
        // The key is held for the helper that set it, and goes when that process does.
        this._cancelWatch = accelerator ? Gio.bus_watch_name(Gio.BusType.SESSION, invocation.get_sender(),
            Gio.BusNameWatcherFlags.NONE, null, () => {
                this._cancelOff();
                this._cancelKey = '';
            }) : 0;
        this._syncCancel();
        invocation.return_value(new GLib.Variant('(b)', [true]));
    }

    /** Whether a dictation can be cancelled now. */
    cancellable(active) {
        this._cancelling = active;
        this._syncCancel();
    }

    _syncCancel() {
        if (!this._cancelling || !this._cancelKey) {
            this._cancelOff();
        } else if (!this._cancelAction) {
            this._cancelAction = global.display.grab_accelerator(this._cancelKey, Meta.KeyBindingFlags.IGNORE_AUTOREPEAT);
            if (this._cancelAction)
                Main.wm.allowKeybinding(Meta.external_binding_name_for_action(this._cancelAction), Shell.ActionMode.ALL);
        }
    }

    _cancelOff() {
        if (!this._cancelAction)
            return;
        const name = Meta.external_binding_name_for_action(this._cancelAction);
        global.display.ungrab_accelerator(this._cancelAction);
        Main.wm.allowKeybinding(name, Shell.ActionMode.NONE);
        this._cancelAction = 0;
    }

    _press() {
        const bare = !this._mask;
        if (this._holding || (bare && !this._grabKeys(false)))
            return;
        this._holding = true;
        this._pressedAt = now();
        // A bare key ends on its release; this only caps it.
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, bare ? HOLD_LIMIT_S * 1000 : HOLD_POLL_MS, () => {
            const held = !bare && (global.get_pointer()[2] & this._mask) === this._mask;
            if (held && now() - this._pressedAt < HOLD_LIMIT_S)
                return GLib.SOURCE_CONTINUE;
            this._timer = 0;
            this._end();
            return GLib.SOURCE_REMOVE;
        });
        this._object.emit_signal('Activated', null);
    }

    /** Takes the keyboard on a hidden actor (`probe`: and gives it back at once). False when the Shell refuses. */
    _grabKeys(probe) {
        const actor = new St.Widget({reactive: true, can_focus: true, opacity: 0, width: 1, height: 1});
        let grab = null;
        try {
            Main.uiGroup.add_child(actor);
            grab = Main.pushModal(actor, {actionMode: Shell.ActionMode.NORMAL});
        } catch (error) {
            console.error(`Superwhisper: keyboard grab: ${error.message}`);
        }
        if (!grab) {
            actor.destroy();
            return false;
        }
        this._modal = {actor, grab};
        if (probe) {
            this._popModal();
            return true;
        }
        actor.connect('key-release-event', (_actor, event) => {
            if (event.get_key_symbol() === this._keyval)
                this._end();
            return Clutter.EVENT_STOP;
        });
        return true;
    }

    _popModal() {
        const modal = this._modal;
        this._modal = null;
        if (!modal)
            return;
        try {
            Main.popModal(modal.grab);
        } catch (error) {
            console.error(`Superwhisper: keyboard release: ${error.message}`);
        }
        modal.actor.destroy();
    }

    /** Every way a hold ends: release, the cap, a new bind, disable. */
    _end() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = 0;
        }
        this._popModal();
        if (this._holding) {
            this._holding = false;
            this._object?.emit_signal('Deactivated', null);
        }
    }

    _ungrab() {
        if (this._bindWatch)
            Gio.bus_unwatch_name(this._bindWatch);
        this._bindWatch = 0;
        if (this._action) {
            const name = Meta.external_binding_name_for_action(this._action);
            global.display.ungrab_accelerator(this._action);
            Main.wm.allowKeybinding(name, Shell.ActionMode.NONE);
        }
        this._action = 0;
        this._end();
    }

    destroy() {
        this._ungrab();
        this._cancelOff();
        if (this._cancelWatch)
            Gio.bus_unwatch_name(this._cancelWatch);
        global.display.disconnect(this._signal);
        this._object.unexport();
        this._object = null;
    }
}

export default class SuperwhisperExtension extends Extension {
    enable() {
        this._state = {};
        this._indicator = null;
        this._hosted = false;
        this._tray = null;
        this._stateSignal = 0;
        this._fallbackIcon = Gio.FileIcon.new(this.dir.get_child('superwhisper.svg'));
        this._overlay = new Overlay();
        this._dictatedAt = -Infinity;
        this._paste = new Paste(this.dir,
            () => DELIVERING.has(this._state?.Phase) || now() - this._dictatedAt < PASTE_GRACE_S,
            () => DICTATING.has(this._state?.Phase));
        this._hold = new Hold();
        this._ownerId = Gio.bus_own_name(Gio.BusType.SESSION, SHELL_OVERLAY, Gio.BusNameOwnerFlags.NONE,
            null, null, null);
        this._indicatorWatch = Gio.bus_watch_name(Gio.BusType.SESSION, INDICATOR, Gio.BusNameWatcherFlags.NONE,
            (_connection, _name, owner) => this._indicatorAppeared(owner),
            () => this._indicatorVanished());
        // A StatusNotifier host, such as the AppIndicator extension, already
        // shows the indicator's tray item; a second button would double it.
        this._watcherWatch = Gio.bus_watch_name(Gio.BusType.SESSION, WATCHER, Gio.BusNameWatcherFlags.NONE,
            () => {
                this._hosted = true;
                this._syncTray();
            },
            () => {
                this._hosted = false;
                this._syncTray();
            });
    }

    disable() {
        Gio.bus_unwatch_name(this._watcherWatch);
        Gio.bus_unwatch_name(this._indicatorWatch);
        Gio.bus_unown_name(this._ownerId);
        this._unsubscribe();
        this._tray?.destroy();
        this._tray = null;
        this._overlay.destroy();
        this._overlay = null;
        this._paste.destroy();
        this._paste = null;
        this._hold.destroy();
        this._hold = null;
        this._fallbackIcon = null;
        this._state = null;
    }

    _indicatorAppeared(owner) {
        this._unsubscribe();
        this._indicator = owner;
        this._state = {};
        this._stateSignal = Gio.DBus.session.signal_subscribe(owner, PROPERTIES, 'PropertiesChanged', INDICATOR_PATH,
            INDICATOR, Gio.DBusSignalFlags.NONE, (_c, _s, _p, _i, _n, args) => {
                const [, changed] = args.recursiveUnpack();
                this._apply(changed);
            });
        call(owner, INDICATOR_PATH, PROPERTIES, 'GetAll', new GLib.Variant('(s)', [INDICATOR]), '(a{sv})', reply => {
            if (reply && this._indicator === owner)
                this._apply(reply.recursiveUnpack()[0]);
        });
        this._syncTray();
    }

    _indicatorVanished() {
        this._unsubscribe();
        // Its last phase no longer holds: a dictation it showed gets the
        // usual few seconds, not an open-ended one.
        if (DICTATING.has(this._state?.Phase))
            this._dictatedAt = now();
        this._state = {};
        this._indicator = null;
        this._hold?.cancellable(false);
        this._overlay.hide();
        this._syncTray();
    }

    _unsubscribe() {
        if (this._stateSignal)
            Gio.DBus.session.signal_unsubscribe(this._stateSignal);
        this._stateSignal = 0;
    }

    _apply(changed) {
        if (changed.Version > INDICATOR_VERSION)
            console.warn(`Superwhisper: indicator state version ${changed.Version} is newer than this extension`);
        if (DICTATING.has(this._state.Phase) && !DICTATING.has(changed.Phase ?? this._state.Phase))
            this._dictatedAt = now();
        Object.assign(this._state, changed);
        this._hold?.cancellable(CANCELLABLE.has(this._state.Phase) || this._state.CancellableFileDecode === true);
        if ('Background' in changed || 'Border' in changed || 'Accent' in changed)
            this._overlay.theme(this._state);
        this._overlay.apply(this._state);
    }

    _syncTray() {
        const owner = this._hosted ? null : this._indicator;
        if (this._tray && this._tray.owner === owner)
            return;
        this._tray?.destroy();
        this._tray = owner ? new TrayButton(this.uuid, owner, this._fallbackIcon) : null;
    }
}
