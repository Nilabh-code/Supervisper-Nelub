#!/usr/bin/env python3
"""One-shot cursor context: read only the focused, editable paste target.
The Rust caller bounds the entire process, including inaccessible AT-SPI peers.
"""
import json,os,sys,time
import gi
gi.require_version('Atspi','2.0')
from gi.repository import Atspi
from desktop_portal import accessibility_bus

# KDE applications put their menus ahead of the editor in the tree (KWrite's
# menus are 560 of its 668 nodes), so the field lay past the node limit and a
# dictation had no cursor context: no space before it. No field is in a menu.
KDE='KDE' in os.environ.get('XDG_CURRENT_DESKTOP','').upper().split(':')
MENUS=(Atspi.Role.MENU_BAR,Atspi.Role.MENU)

def read(target):
 # Atspi.init() aborts the process when the accessibility bus is unreachable.
 if not accessibility_bus():return None
 Atspi.init();Atspi.set_timeout(80,80)
 deadline=time.monotonic()+.2
 desktop=Atspi.get_desktop(0)
 for i in range(desktop.get_child_count()):
  app=desktop.get_child_at_index(i)
  if app.get_process_id()!=target.get('pid'):continue
  pending=[app];seen=0
  while pending and seen<500 and time.monotonic()<deadline:
   node=pending.pop();seen+=1
   state=node.get_state_set()
   # Qt leaves FOCUSED on table cells, tabs and list items that no longer
   # have focus, so a focused node that is not an editable field is skipped,
   # not taken as the answer.
   if state.contains(Atspi.StateType.FOCUSED) and node.get_role() in (Atspi.Role.ENTRY,Atspi.Role.TEXT) and state.contains(Atspi.StateType.EDITABLE) and node.is_text():
    t=node.get_text_iface();offset=t.get_caret_offset()
    if t.get_n_selections():
     selection=Atspi.Text.get_selection(t,0);offset=min(selection.start_offset,selection.end_offset)
    if offset<0 or offset>t.get_character_count():return None
    before=Atspi.Text.get_text(t,offset-1,offset) if offset else None
    after=Atspi.Text.get_text(t,offset,offset+1) if offset<t.get_character_count() else None
    # Bound the read so large editor buffers do not cross AT-SPI in full.
    preceding=Atspi.Text.get_text(t,max(0,offset-4096),offset) if offset else ''
    stripped=preceding.rstrip()
    skipped=preceding[len(stripped):]
    return {
     'before':before,
     'after':after,
     'last_non_whitespace_before':stripped[-1:] or None,
     'has_newline_before_last_non_whitespace':'\n' in skipped or '\r' in skipped,
     # The field's length before the paste, for confirm-paste.py.
     'chars':t.get_character_count(),
    }
   if KDE and node.get_role() in MENUS:continue
   pending.extend(node.get_child_at_index(j) for j in range(min(node.get_child_count(),100)))
 return None
try:result=read(json.loads(sys.stdin.readline()))
except Exception as error:
 print(type(error).__name__,file=sys.stderr);result=None
print(json.dumps(result),flush=True)
