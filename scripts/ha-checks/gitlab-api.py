"""Run inside an authorized manager over SSH. Emit only acceptance metadata."""
import base64
import hashlib
from html.parser import HTMLParser
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.parse
import uuid

op, slug = sys.argv[1:3]
if not slug.startswith("bdz-ha-probe-") or not slug.replace("-", "").isalnum():
    sys.exit("invalid acceptance project name")
payload = json.load(sys.stdin) if not sys.stdin.isatty() else {}
host = 'gitlab.teleport.gribovka.ru'
cookies = {}
class Form(HTMLParser):
    token = csrf = None
    login = False
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'form':
            self.login = urllib.parse.urlsplit(a.get('action','')).path == '/users/sign_in'
        if tag == 'input' and self.login and a.get('name') == 'authenticity_token':
            self.token = a.get('value')
        if tag == 'meta' and a.get('name') == 'csrf-token':
            self.csrf = a.get('content')
    def handle_endtag(self, tag):
        if tag == 'form': self.login = False

def call(method, path, body=None, typ=None, csrf=None):
    if not path.startswith('/') or path.startswith('//'): raise ValueError('relative path required')
    h={'Host':host,'X-Forwarded-Proto':'https','Origin':'https://'+host}
    if cookies: h['Cookie']='; '.join(k+'='+v for k,v in cookies.items())
    if typ: h['Content-Type']=typ
    if csrf: h['X-CSRF-Token']=csrf
    c=HTTPConnection('127.0.0.1',8080,timeout=25)
    c.request(method,path,body,h);r=c.getresponse();data=r.read()
    for k,v in r.getheaders():
        if k.lower()=='set-cookie':
            jar=SimpleCookie();jar.load(v);cookies.update({k:v.value for k,v in jar.items()})
    st,loc=r.status,r.getheader('Location','');c.close()
    return st,loc,data

def check(status, permitted, step):
    if status not in permitted: raise RuntimeError(f'{step} returned HTTP {status}')

def get_form(path):
    for _ in range(5):
        st,loc,data=call('GET',path)
        if st in [301,302,303]:
            u=urllib.parse.urlsplit(loc)
            if u.hostname and u.hostname!=host: raise RuntimeError('unexpected redirect')
            path=u.path+('?' + u.query if u.query else '')
            continue
        check(st,[200],path);f=Form();f.feed(data.decode());return f
    raise RuntimeError('redirect loop')

# Keep a single browser-equivalent session only in root-owned tmpfs on a survivor.
session_path = Path('/run') / (slug + '.cookies')
if op in ('check-session', 'close-session'):
    cookies.update(json.loads(session_path.read_text()))
    if op == 'check-session':
        st, _, data = call('GET', '/api/v4/user')
        check(st, [200], 'pre-outage session')
        assert json.loads(data)['username'] == 'root'
    else:
        try:
            csrf = get_form('/').csrf
            if csrf:
                call('POST', '/users/sign_out', urllib.parse.urlencode({'authenticity_token': csrf}),
                     'application/x-www-form-urlencoded', csrf)
        finally:
            session_path.unlink(missing_ok=True)
    print(json.dumps({'session': op}))
    sys.exit(0)

cid=subprocess.check_output(['docker','ps','-q','--filter','label=com.docker.swarm.service.name=bdz_gitlab'],text=True).split()
if len(cid)!=1: raise RuntimeError('expected one local GitLab web task')
pw=subprocess.check_output(['docker','exec',cid[0],'cat','/run/secrets/gitlab_root_password']).decode().strip()
token=get_form('/users/sign_in').token
st,loc,_=call('POST','/users/sign_in',urllib.parse.urlencode({'authenticity_token':token,'user[login]':'root','user[password]':pw}),'application/x-www-form-urlencoded')
del pw
check(st,[302,303],'sign-in')
st,_,data=call('GET','/api/v4/user');check(st,[200],'current user');assert json.loads(data)['username']=='root'
csrf=get_form(urllib.parse.urlsplit(loc).path or '/').csrf
if not csrf: raise RuntimeError('missing CSRF token')
if op == 'open-session':
    os.umask(0o077)
    temp = session_path.with_suffix('.tmp')
    temp.write_text(json.dumps(cookies))
    temp.chmod(0o600)
    temp.replace(session_path)
    print(json.dumps({'session': 'opened'}))
    sys.exit(0)
path='/api/v4/projects/'+urllib.parse.quote('root/'+slug,safe='')
st,_,data=call('GET',path)
if op=='init' and st==404:
    st,_,data=call('POST','/api/v4/projects',json.dumps({'name':slug,'path':slug,'visibility':'private','initialize_with_readme':True}),'application/json',csrf)
    check(st,[201],'create project')
else: check(st,[200],'project read')
project=json.loads(data); assert project['path_with_namespace']=='root/'+slug and project['visibility']=='private'
path='/api/v4/projects/'+str(project['id']);out={'id':project['id'],'project':project['path_with_namespace']}
if op == 'move-gitaly':
    destination = 'ha-repositories'
    moves_path = path + '/repository_storage_moves'
    st, _, data = call('GET', moves_path)
    check(st, [200], 'list project storage moves')
    moves = [m for m in json.loads(data) if m['destination_storage_name'] == destination]
    if project.get('repository_storage') != destination:
        active = next((m for m in moves if m['state'] in ('initial', 'scheduled', 'started', 'replicated')), None)
        if active is None:
            st, _, data = call('POST', moves_path, json.dumps({'destination_storage_name': destination}), 'application/json', csrf)
            check(st, [201,202], 'schedule repository move')
            active = json.loads(data)
        for _ in range(75):
            st, _, data = call('GET', moves_path + '/' + str(active['id']))
            check(st, [200], 'project storage move status')
            move = json.loads(data)
            if move['state'] == 'finished':
                break
            if move['state'] in ('failed','cleanup failed','cleanup_failed'):
                raise RuntimeError('Project storage move ended in ' + move['state'])
            time.sleep(2)
        else:
            raise TimeoutError('Project storage move is still pending')
        out['move_id'] = active['id']
    st, _, data = call('GET', path)
    check(st, [200], 'read migrated project')
    assert json.loads(data)['repository_storage'] == destination
    out['storage'] = destination
if op == 'select-gitaly':
    destination = 'ha-repositories'
    assert project.get('repository_storage') == destination
    settings = '/api/v4/application/settings'
    st, _, data = call('GET', settings)
    check(st, [200], 'read storage allocation settings')
    old = json.loads(data)['repository_storages_weighted']
    assert set(old) <= {'default', destination}
    weights = {'default': 0, destination: 100}
    if old != weights:
        st, _, data = call('PUT', settings, json.dumps({'repository_storages_weighted':weights}), 'application/json', csrf)
        check(st, [200], 'update storage allocation')
    st, _, data = call('GET', settings)
    check(st, [200], 'verify storage allocation')
    assert json.loads(data)['repository_storages_weighted'] == weights
    out['weights'] = weights
if op=='init':
    key=payload['key'].strip(); title='HA acceptance '+slug
    st,_,d=call('GET',path+'/deploy_keys');check(st,[200],'list deploy keys')
    existing=[v for v in json.loads(d) if v['title']==title]
    if existing: assert existing[0]['key'].split()[:2]==key.split()[:2] and existing[0]['can_push']
    else:
        st,_,d=call('POST',path+'/deploy_keys',json.dumps({'title':title,'key':key,'can_push':True}),'application/json',csrf)
        check(st,[201],'add scoped deploy key')
    out['branch']=project.get('default_branch') or 'main'
if op in ('init','probe'):
    for item in payload.get('previous',[]):
        st,_,b=call('GET',item['path']);check(st,[200],'read previous upload')
        assert hashlib.sha256(b).hexdigest()==item['sha256']
    b=os.urandom(4096);bound='bdz-'+uuid.uuid4().hex; filename='proof-'+uuid.uuid4().hex+'.bin'
    body=(' --'+bound).lstrip().encode()+b'\r\n'+('Content-Disposition: form-data; name="file"; filename="'+filename+'"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()+b+b'\r\n--'+bound.encode()+b'--\r\n'
    st,_,d=call('POST',path+'/uploads',body,'multipart/form-data; boundary='+bound,csrf);check(st,[201],'upload')
    raw=json.loads(d);url=raw['url'];assert url.startswith('/uploads/'); download=raw.get('full_path') or ('/'+project['path_with_namespace']+url);assert download.startswith('/') and not download.startswith('//')
    st,_,back=call('GET',download);check(st,[200],'new upload read')
    assert b==back;out['upload']={'path':download,'sha256':hashlib.sha256(b).hexdigest()}
if op=='remove-key':
    st,_,d=call('GET',path+'/deploy_keys');check(st,[200],'list scoped key')
    for key in json.loads(d):
        if key['title']=='HA acceptance '+slug:
            st,_,_=call('DELETE',path+'/deploy_keys/'+str(key['id']),csrf=csrf);check(st,[204,200],'remove scoped deploy key')
    st,_,d=call('GET',path+'/deploy_keys');check(st,[200],'verify key removal')
    assert all(key['title'] != 'HA acceptance '+slug for key in json.loads(d))
call('POST','/users/sign_out',urllib.parse.urlencode({'authenticity_token':csrf}),'application/x-www-form-urlencoded',csrf)
print(json.dumps(out))
