#!/usr/bin/env python3
"""Stateless MPRIS adapter. Rust owns suppression, identity and restoration."""
import gi,json,sys
from gi.repository import Gio,GLib
bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
def call(dest,path,interface,method,args=None):
 return bus.call_sync(dest,path,interface,method,args,None,Gio.DBusCallFlags.NONE,400,None).unpack()
def players(prefix):
 out=[]
 for name in call('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','ListNames')[0]:
  if not name.startswith('org.mpris.MediaPlayer2.') or (prefix and not name.startswith('org.mpris.MediaPlayer2.'+prefix)):continue
  owner=None
  try:
   owner=call('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus','GetNameOwner',GLib.Variant('(s)',(name,)))[0]
   props=call(owner,'/org/mpris/MediaPlayer2','org.freedesktop.DBus.Properties','GetAll',GLib.Variant('(s)',('org.mpris.MediaPlayer2.Player',)))[0]
   out.append({'owner':owner,'name':name,'status':props.get('PlaybackStatus'),'track':str(props.get('Metadata',{}).get('mpris:trackid','')),'canPause':props.get('CanPause',False),'canPlay':props.get('CanPlay',False)})
  except GLib.Error:
   if owner:out.append({'owner':owner,'unavailable':True})
 return out
print(json.dumps({'ready':True}),flush=True)
for line in sys.stdin:
 req=json.loads(line)
 try:
  if req['command']=='list':result={'players':players(req.get('scope',''))}
  else:
   method={'pause':'Pause','play':'Play'}[req['command']]
   call(req['owner'],'/org/mpris/MediaPlayer2','org.mpris.MediaPlayer2.Player',method)
   result={'ok':True}
  print(json.dumps({'id':req['id'],**result}),flush=True)
 except Exception as e:print(json.dumps({'id':req.get('id'), 'error':str(e)}),flush=True)
