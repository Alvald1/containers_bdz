"""Append one read-only mount while preserving Docker Compose's canonical task spec."""
import http.client
import json
import re
import socket
import sys
from urllib.parse import quote

name=sys.argv[1]
if not re.fullmatch(r'bdz_postgres-[123]',name):
    raise SystemExit('Expected one BDZ PostgreSQL service')
class Engine(http.client.HTTPConnection):
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(15)
        self.sock.connect('/var/run/docker.sock')

def request(method,path,body=None):
    conn=Engine('localhost')
    try:
        conn.request(method,path,body=None if body is None else json.dumps(body),
                     headers={'Content-Type':'application/json'})
        r=conn.getresponse();data=r.read()
        if r.status not in (200, 201):
            raise RuntimeError(f'Docker API {method} {path}: HTTP {r.status}')
        return json.loads(data) if data else None
    finally:
        conn.close()

version=request('GET','/version')['ApiVersion']
item=request('GET',f'/v{version}/services/{name}')
spec=item['Spec']
if spec['Name']!=name:
    raise RuntimeError('Unexpected service identity')
mounts=spec['TaskTemplate']['ContainerSpec']['Mounts']
new={'Type':'bind','Source':'/etc/bdz-gitaly-cluster/postgres-entrypoint.py',
     'Target':'/usr/local/bin/postgres-entrypoint.py','ReadOnly':True}
if new in mounts:
    sys.exit(0)
if any(m['Target']==new['Target'] for m in mounts):
    raise RuntimeError('A competing entrypoint mount already exists')
mounts.append(new)
request('POST',f'/v{version}/services/{quote(item["ID"])}/update?version={item["Version"]["Index"]}&registryAuthFrom=spec',spec)
