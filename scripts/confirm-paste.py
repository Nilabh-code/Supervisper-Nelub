#!/usr/bin/env python3
"""Did a paste land? Reads the paste target's focused element over AT-SPI.

Prints a JSON object whose `result` is one of:
  landed    the focused editable field now holds the pasted text: exactly,
            after normalising spacing, quotes and dashes, split across nodes
            (rich editors keep one node per paragraph), or the field grew by
            about the text's length
  missing   a focused editable field is readable, but none of that happened
  not_text  the app exposes its interface and the focused element takes no text
  unknown   nothing to go on: no bus, a password field, or an app that does not
            expose its interface (terminals, Quickshell, many games)
Only the last two kinds of evidence are absent, never inferred: an app that
shows nothing over AT-SPI is unknown, not a failure.

The other fields describe what was looked at, for `last.paste_check` and
(mapped onto fixed values by the daemon) paste reports: the focused role, the
toolkit, how many editable fields had focus, the field's length before and
after, and how the text matched. Never the text itself.
"""
import json,re,sys,time,subprocess,unicodedata
import gi
gi.require_version('Atspi','2.0')
from gi.repository import Atspi
from desktop_portal import accessibility_bus

started=time.monotonic()
facts={}
def answer(result,**extra):
    facts.update(extra)
    facts['check_ms']=round((time.monotonic()-started)*1000)
    print(json.dumps(dict(result=result,**facts)),flush=True);sys.exit(0)

# Atspi.init() aborts the process when the accessibility bus is unreachable.
if not accessibility_bus():answer('unknown',why='accessibility bus unavailable')
Atspi.init();Atspi.set_timeout(200,200)
req=json.loads(sys.stdin.readline());target=req['target'];pasted=req['pasted'].strip()
# The focused field's length before the paste, when the cursor-context read
# found one (single-line and plain text fields).
chars_before=req.get('chars_before')
if isinstance(chars_before,int):facts['chars_before']=chars_before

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

def role_name(node):
    try:return node.get_role_name() or ''
    except Exception:return ''

def look():
    """(exposes UI, focused editable text nodes, a non-editable node is focused, password focused)"""
    pids=descendants(target['pid']);exposes=False;editable=[];other=False;private=False
    desktop=Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        try:
            app=desktop.get_child_at_index(i)
            if app.get_process_id() not in pids:continue
            if app.get_child_count()>0:exposes=True
            if 'toolkit' not in facts:
                try:
                    facts['toolkit']=app.get_toolkit_name() or ''
                    facts['toolkit_version']=app.get_toolkit_version() or ''
                    facts['app_name']=app.get_name() or ''
                except Exception:pass
        except Exception:continue
        # One process can own several windows (Chromium, Electron): look only
        # in the active one when the toolkit marks it, else in all of them.
        windows=[]
        try:
            for j in range(min(app.get_child_count(),50)):
                child=app.get_child_at_index(j)
                if child and child.get_state_set().contains(Atspi.StateType.ACTIVE):windows.append(child)
        except Exception:windows=[]
        pending=windows or [app];seen=0
        while pending and seen<1000:
            try:
                node=pending.pop();seen+=1
                state=node.get_state_set()
                if state.contains(Atspi.StateType.FOCUSED) and node is not app:
                    if node.get_role()==Atspi.Role.PASSWORD_TEXT:private=True
                    elif state.contains(Atspi.StateType.EDITABLE) and node.is_text():
                        editable.append(node);facts['role']=role_name(node)
                    else:
                        other=True;facts.setdefault('role',role_name(node))
                pending.extend(node.get_child_at_index(j) for j in range(min(node.get_child_count(),200)))
            except Exception:continue
    return exposes,editable,other,private

OBJECT='\ufffc'
def own_text(node):
    try:
        t=node.get_text_iface();n=t.get_character_count()
        return Atspi.Text.get_text(t,0,n) if n<=65536 else None
    except Exception:return None

def text_of(node):
    """(the field's text, whether all of it was read). Chromium, Electron and
    WebKit editors give their editing area one placeholder character per
    child (a paragraph, a line) and keep the words in the children, so read
    those too, for at most 100 ms, 2000 nodes and 64K characters. A partial
    read can show the text landed but never that it is missing."""
    text=own_text(node)
    if text is None or OBJECT not in text:return text,text is not None
    parts=[];pending=[node];seen=0;size=0;stop=time.monotonic()+.1;cut=False
    while pending and seen<2000 and size<=65536:
        if time.monotonic()>stop:break
        try:
            current=pending.pop(0);seen+=1
            own=own_text(current) if current is not node else text
            if own:
                words=own.replace(OBJECT,'')
                if words:parts.append(words);size+=len(words)
            if own is None or OBJECT in own:
                count=current.get_child_count()
                if count>500:cut=True
                pending.extend(current.get_child_at_index(j) for j in range(min(count,500)))
        except Exception:continue
    whole=not pending and not cut
    if not whole:facts['walk_truncated']=True
    return '\n'.join(parts),whole

QUOTES=str.maketrans({'‘':"'",'’':"'",'‚':"'",'“':'"','”':'"','„':'"',
                      '–':'-','—':'-','−':'-',' ':' ','…':'...'})
def normal(s):
    """Spacing, quotes, dashes and case as editors commonly rewrite them."""
    s=unicodedata.normalize('NFKC',s).translate(QUOTES).casefold()
    return re.sub(r'\s+',' ',s).strip()

def match(texts):
    """How the pasted text shows in the focused fields: exact, normalized,
    split (its start and end, in different nodes), or none."""
    if any(pasted in t for t in texts):return 'exact'
    want=normal(pasted);have=[normal(t) for t in texts]
    if want and any(want in h for h in have):return 'normalized'
    # Long text: a rich editor keeps one node per paragraph, so look for the
    # first and last words anywhere in the focused fields.
    if len(want)>=40:
        head,tail=want[:24],want[-24:]
        if any(head in h for h in have) and any(tail in h for h in have):return 'split'
    return 'none'

if not pasted:answer('unknown',why='nothing pasted')
facts['pasted_chars']=len(pasted)
# Toolkits update their tree a little after the keystroke: keep looking for a
# second before deciding the text is not there.
deadline=time.monotonic()+1.2;saw_editable=False;saw_other=False;exposes=False;first=None
while time.monotonic()<deadline:
    exposes,editable,other,private=look()
    if private:answer('unknown',why='password field')
    reads=[text_of(n) for n in editable]
    texts=[t for t,_ in reads if t is not None]
    complete=[t for t,whole in reads if t is not None and whole]
    found=match(texts)
    counts=[len(t) for t in complete]
    if counts:
        facts['chars_after']=max(counts)
        if first is None:first=max(counts)
    facts['editable']=len(editable);facts['match']=found
    if found!='none':answer('landed')
    # The field grew by about the text's length: it landed, rewritten past
    # recognition (autocorrect, smart formatting) or in a node not read.
    baseline=chars_before if isinstance(chars_before,int) else None
    if baseline is not None and counts and max(counts)-baseline>=0.8*len(pasted):
        answer('landed',grew=True)
    # Only a field that could be read counts as evidence of a miss.
    saw_editable=saw_editable or bool(complete);saw_other=saw_other or other
    time.sleep(.15)
if first is not None and 'chars_after' in facts and facts['chars_after']!=first:facts['changed_while_checking']=True
if saw_editable:answer('missing')
if exposes and saw_other:answer('not_text')
if facts.get('walk_truncated'):answer('unknown',why='field too large to read whole')
answer('unknown',why='no focused element exposed')
