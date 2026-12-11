"""Install the Praefect HBA rule one streaming Patroni member at a time."""
from pathlib import Path
import hashlib
import json
import shlex
import subprocess
import time

root = Path(__file__).resolve().parents[1]
source = "/etc/bdz-gitaly-cluster/postgres-entrypoint.py"
target = "/usr/local/bin/postgres-entrypoint.py"
pinned = hashlib.sha256((root/"ansible/roles/gitlab/files/postgres/entrypoint.py").read_bytes()).hexdigest()

def remote(n, command, **kwargs):
    args = ["ssh","-o","BatchMode=yes","-o","ConnectTimeout=6","-o","StrictHostKeyChecking=yes",
            "-F",str(root.parent/"bdz_basynya/ansible/vault/workload-ssh.conf"),
            "-o",f'UserKnownHostsFile="{root}/ansible/.cache/proxmox-known-hosts"',
            "-J",f"leaf0{n}",f"bdz@10.61.{10*n}.11",command]
    return subprocess.check_output(args, text=True, timeout=70, **kwargs).strip()

def pg(n, argv, **kwargs):
    svc=f"bdz_postgres-{n}"
    return remote(n, f'id=$(sudo -n docker ps -q --filter label=com.docker.swarm.service.name={svc}); test -n "$id" && sudo -n docker exec -i "$id" '+shlex.join(argv), **kwargs)

def healthy():
    for _ in range(120):
        try:
            # Try all three management APIs even when a returning node is starting.
            for n in (1,2,3):
                try:
                    members=json.loads(pg(n,["curl","-fsS","--max-time","3","http://127.0.0.1:8008/cluster"]))["members"]
                    break
                except (subprocess.SubprocessError,ValueError):
                    continue
            else:
                raise ValueError("No Patroni API")
            roles={m['role']:int(m['name'][-1]) for m in members}
            if len(members)==3 and set(roles)=={'leader','sync_standby','replica'} and all(
                    m['state']==('running' if m['role']=='leader' else 'streaming') and int(m.get('lag') or 0)<1048576 for m in members):
                return roles
        except (ValueError,KeyError):
            pass
        time.sleep(3)
    raise RuntimeError("Three-member synchronous Patroni cluster did not converge")

def mounted(n):
    raw=remote(n,"sudo -n docker service inspect --format '{{json .Spec.TaskTemplate.ContainerSpec.Mounts}}' "+f"bdz_postgres-{n}")
    return any(m['Source']==source and m['Target']==target and m.get('ReadOnly') for m in json.loads(raw))

roles=healthy()
order=[roles[k] for k in ('replica','sync_standby','leader')]
for n in order:
    if mounted(n):
        continue
    actual=pg(n,['sha256sum',target]).split()[0]
    if actual!=pinned:
        raise RuntimeError(f"VM {170+n}: original entrypoint differs from the checked-in source")
    roles=healthy()
    if roles['leader']==n:
        candidate=roles['sync_standby']
        print('Planned switchover:',n,'->',candidate,flush=True)
        program="""import base64,json,sys,urllib.request
from pathlib import Path
secret=Path('/run/secrets/patroni_api_password').read_text().strip()
auth=base64.b64encode(('patroni:'+secret).encode()).decode()
data=json.dumps(dict(leader=sys.argv[1],candidate=sys.argv[2])).encode()
req=urllib.request.Request('http://127.0.0.1:8008/switchover',data,headers={'Authorization':'Basic '+auth,'Content-Type':'application/json'})
with urllib.request.urlopen(req,timeout=60) as response: print(response.status)
"""
        pg(n,['/opt/patroni/bin/python','-',f'postgres-{n}',f'postgres-{candidate}'],input=program)
        roles=healthy()
        if roles['leader']==n:
            raise RuntimeError("Switchover not confirmed")
    print("Applying private Praefect HBA on standby",n,flush=True)
    updater=(root/'ansible/gitaly-cluster/attach-pg-entrypoint.py').read_text()
    remote(n,f"sudo -n python3 - bdz_postgres-{n}",input=updater)
    query="select count(*) from pg_hba_file_rules where database=ARRAY['praefect_production'] and user_name=ARRAY['praefect'] and auth_method='scram-sha-256' and error is null"
    for _ in range(150):
        try:
            exists=pg(n,['gosu','postgres','psql','-XAt','-d','postgres','-c',query])
            if exists=='1': break
        except subprocess.SubprocessError:
            pass
        time.sleep(3)
    else:
        raise RuntimeError(f'VM {170+n}: HBA not loaded')
    print("Rejoined",n,healthy(),flush=True)
for n in (1,2,3):
    if not mounted(n): raise RuntimeError('Missing durable database mount')
    remote(n,'sudo -n touch /etc/bdz-gitaly-cluster/pg-enabled')
