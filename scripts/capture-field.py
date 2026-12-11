#!/usr/bin/env python3
"""AT-SPI field adapter. Reads only the focused editable input of the paste target."""
import json,sys,time,subprocess,signal
pending_submit=False
private_focused=False
class PrivateField(Exception):pass
def notified(*args):
    global pending_submit
    pending_submit=True
signal.signal(signal.SIGUSR1,notified)
import gi
gi.require_version('Atspi','2.0')
from gi.repository import Atspi,GLib
from desktop_portal import accessibility_bus
# Atspi.init() aborts the process when the accessibility bus is unreachable.
if not accessibility_bus():
    print(json.dumps({'ready':False,'error':'accessibility bus unavailable'}),flush=True);sys.exit(0)
Atspi.init();Atspi.set_timeout(250,250)
print(json.dumps({'ready':True}),flush=True)
req=json.loads(sys.stdin.readline());target=req['target'];started=time.monotonic();last=None;field=None;reason=None

def descendants(pid):
    found={int(pid)}
    try:
        rows=subprocess.check_output(['ps','-e','-o','pid=,ppid='],text=True,timeout=.4).splitlines()
        children={}
        for row in rows:
            child,parent=map(int,row.split())
            children.setdefault(parent,[]).append(child)
        pending=[int(pid)]
        while pending:
            child=children.get(pending.pop(),[])
            found.update(child);pending.extend(child)
    except Exception:pass
    return found

def desktop_ok():
    try:
        locked=json.loads(subprocess.check_output(['hyprctl','-j','locked'],timeout=.4,stderr=subprocess.DEVNULL))
        active=json.loads(subprocess.check_output(['hyprctl','-j','activewindow'],timeout=.4,stderr=subprocess.DEVNULL))
        return locked.get('locked') is False and active.get('address')==target.get('address') and active.get('pid')==target.get('pid')
    except Exception:return False

def focused(expected=None):
    global private_focused
    deadline=time.monotonic()+.5
    # Toolkits may create their accessibility bridge or renderer after the paste.
    # Refresh descendants instead of freezing the process tree at startup.
    target_pids=descendants(target['pid'])
    desktop=Atspi.get_desktop(0)
    candidates=[]
    for i in range(desktop.get_child_count()):
        try:
            app=desktop.get_child_at_index(i)
            if app.get_process_id() not in target_pids:continue
        except Exception:continue
        pending=[app];seen=0
        while pending and seen<1000 and time.monotonic()<deadline:
            try:
                node=pending.pop();seen+=1
                state=node.get_state_set()
                if state.contains(Atspi.StateType.FOCUSED):
                    # Chromium and webviews expose contenteditable controls with roles
                    # other than ENTRY/TEXT. The editable and text interfaces are the
                    # stable contract; PASSWORD_TEXT must remain unreadable.
                    if node.get_role()==Atspi.Role.PASSWORD_TEXT:private_focused=True
                    elif state.contains(Atspi.StateType.EDITABLE) and node.is_text():candidates.append(node)
                pending.extend(node.get_child_at_index(j) for j in range(min(node.get_child_count(),200)))
            except Exception:continue
    if private_focused:raise PrivateField('target field is private')
    if expected:
        for node in candidates:
            try:
                if expected in text(node):return node
            except Exception:pass
    # Chromium can incorrectly expose an empty browser control as focused at the
    # same time as page content. Prefer a populated text entry when no exact
    # inserted-text match is available yet.
    def score(node):
        try:
            value=text(node)
            role=node.get_role()
            return (bool(value),role in (Atspi.Role.ENTRY,Atspi.Role.TEXT),len(value))
        except Exception:return (False,False,0)
    return max(candidates,key=score) if candidates else None

def identity(node):
    """Stable D-Bus identity; GI may return a new proxy for the same object."""
    if node is None:return None
    try:return (node.get_process_id(),node.path)
    except Exception:
        try:return (node.get_process_id(),node.get_accessible_id(),node.get_role(),node.get_index_in_parent())
        except Exception:return None

def field_focused():
    try:
        return (field.get_role()!=Atspi.Role.PASSWORD_TEXT
                and field.get_state_set().contains(Atspi.StateType.EDITABLE)
                and field.get_state_set().contains(Atspi.StateType.FOCUSED))
    except Exception:return False

def text(node):
    if node.get_role()==Atspi.Role.PASSWORD_TEXT:raise PrivateField('target field is private')
    t=node.get_text_iface();n=t.get_character_count()
    if n>65536:raise ValueError('field too large')
    return Atspi.Text.get_text(t,0,n)

def subtree_text(root):
    """Flatten leaf text without duplicating Chromium ancestor summaries."""
    out=[];pending=[root];seen=0
    while pending and seen<2000:
        node=pending.pop();seen+=1
        if node.get_role()==Atspi.Role.PASSWORD_TEXT:raise PrivateField('target field is private')
        if (node is not root and identity(node)!=identity(field)
                and not root.get_state_set().contains(Atspi.StateType.EDITABLE)
                and node.get_state_set().contains(Atspi.StateType.EDITABLE)):
            raise ValueError('reader contains another editable field')
        count=node.get_child_count()
        if count:
            pending.extend(node.get_child_at_index(i) for i in reversed(range(min(count,500))))
            continue
        if node.is_text():
            value=text(node).replace('\ufffc','')
            if value:out.append(value)
        if sum(map(len,out))>65536:raise ValueError('field too large')
    return ''.join(out)

def meaningful(value):
    return any(c.isalnum() for c in value.replace('\ufffc',''))

def resolve_reader(anchor,expected=None):
    """Native inputs use their own text; only Obsidian's cursor proxy climbs."""
    direct=text(anchor)
    if not meaningful(direct) and anchor.get_child_count():
        direct=subtree_text(anchor)
    if meaningful(direct) or 'obsidian' not in target.get('class','').lower():
        return anchor,direct
    node=anchor
    boundaries=(Atspi.Role.APPLICATION,Atspi.Role.FRAME,Atspi.Role.WINDOW,
                Atspi.Role.DOCUMENT_WEB,Atspi.Role.DOCUMENT_FRAME)
    for _ in range(7):
        if node.get_role() in boundaries:break
        value=subtree_text(node)
        if (expected and expected in value) or (not expected and meaningful(value)):
            return node,value
        parent=node.get_parent()
        if parent is None:break
        node=parent
    return anchor,direct

def read_field():
    if field.get_role()==Atspi.Role.PASSWORD_TEXT:raise PrivateField('target field is private')
    # Empty native fields stay empty. Never fall back to a sibling's text.
    if reader_id==field_id:
        value=text(field)
        return subtree_text(field) if not meaningful(value) and field.get_child_count() else value
    # Resolve from the live cursor proxy each time: old CodeMirror sections can
    # remain readable after replacement, so a nonempty old section isn't proof
    # that it is still the current editor content.
    _,value=resolve_reader(field)
    return value

loop=GLib.MainLoop()
def finish(why):
    global reason
    reason=why;loop.quit();return False

def poll():
    global last,field
    try:
        if not desktop_ok():return finish('focus_left')
        if not field_focused():return finish('focus_left')
        value=read_field()
        last=value
        if time.monotonic()-started>=30:return finish('timeout')
    except Exception:return finish('unreadable')
    return True

def submit():
    try:
        if desktop_ok() and field_focused():
            value=read_field()
            global last
            last=value
            finish('submit')
    except Exception:finish('unreadable')
    return False

def check_submit():
    global pending_submit
    if pending_submit:
        pending_submit=False;submit()
    return True

def changed(event,*args):
    global last
    try:
        if identity(event.source)==field_id:
            if not desktop_ok() or not field_focused():return
            value=read_field()
            last=value
    except Exception:pass

def key(event,*args):
    # Only unmodified Return ends English correction capture.
    if event.event_string in ['Return','KP_Enter'] and event.modifiers==0:
        submit()
    return False
try:
    if not desktop_ok():raise ValueError('target not focused')
    field=focused(req['pasted'])
    if field is None:
        if private_focused:raise PrivateField('target field is private')
        raise ValueError('target has no readable accessibility input')
    field_id=identity(field)
    if field_id is None:raise ValueError('target accessibility input has no stable identity')
    reader,last=resolve_reader(field,req['pasted'])
    reader_id=identity(reader)
    deadline=time.monotonic()+1
    while req['pasted'] not in last and time.monotonic()<deadline:
        time.sleep(.05)
        if not desktop_ok() or not field_focused():raise ValueError('paste target changed')
        reader,last=resolve_reader(field,req['pasted'])
        reader_id=identity(reader)
    if req['pasted'] not in last:raise ValueError('paste was not observed in target field')
    # Keep the actual field reference, never switch to another editable object.
    listener=Atspi.DeviceListener.new(key)
    submit_events=Atspi.register_keystroke_listener(listener,None,0,1<<int(Atspi.EventType.KEY_PRESSED_EVENT),Atspi.KeyListenerSyncType.NOSYNC)
    text_listener=Atspi.EventListener.new(changed)
    text_listener.register("object:text-changed")
    GLib.timeout_add(50,check_submit)
    GLib.timeout_add(400,poll)
    loop.run()
    # Freeze the last observed snapshot when capture ends. A final read here
    # can race submission handlers clearing/repopulating the same input.
    print(json.dumps({'id':req['id'],'field':last,'reason':reason,'submit_events':bool(submit_events)}),flush=True)
except Exception as e:print(json.dumps({'id':req['id'],'error':str(e),'private':isinstance(e,PrivateField)}),flush=True)
