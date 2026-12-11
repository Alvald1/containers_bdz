"""Verify the stored branch head and Praefect generation on the specified surviving guests."""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import time

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("nodes",nargs="+",type=int,choices=[1,2,3])
parser.add_argument("--wait",type=int,default=90)
args=parser.parse_args()
root=Path(__file__).resolve().parents[2]
state=json.loads((root/"ansible/.cache/ha-acceptance/state.json").read_text())
slug=state["slug"]
if not re.fullmatch(r"bdz-ha-probe-[0-9]+",slug):
    raise SystemExit("Unexpected acceptance project")
expected=state["commits"][-1]
if not re.fullmatch(r'[0-9a-f]{40}',expected):
    raise SystemExit("Missing recorded commit")

def guest(n,command):
    return subprocess.check_output(["ssh","-o","StrictHostKeyChecking=yes","-o","BatchMode=yes","-o","ConnectTimeout=6",
        "-F",str(root.parent/"bdz_basynya/ansible/vault/workload-ssh.conf"),"-o",f'UserKnownHostsFile="{root}/ansible/.cache/proxmox-known-hosts"',
        "-J",f"leaf0{n}",f"bdz@10.61.{10*n}.11",command],text=True,timeout=25).strip()

def pg(n,database,query):
    return guest(n,f'id=$(sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdz_postgres-{n}); test -n "$id" && sudo -n docker exec -u postgres "$id" psql -XAt -U postgres -d '+database+' -c '+shlex.quote(query))

def verify():
    n=args.nodes[0]
    if len(args.nodes)==3:
        for service in ('bdzrepo_praefect','bdz_gitlab'):
            status=guest(n,"sudo -n docker service inspect --format '{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}' "+service)
            if status not in ('','completed'):
                raise ValueError(f'{service}: update has not converged')
    logical=pg(n,'gitlabhq_production',f"select r.disk_path from project_repositories r join projects p on p.id=r.project_id join shards s on s.id=r.shard_id where p.path='{slug}' and s.name='ha-repositories'")
    if not re.fullmatch(r'@hashed/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}',logical):
        raise ValueError('Project is not registered in ha-repositories')
    q=f"""select r.replica_path,r.primary,r.generation,s.storage,s.generation
      from repositories r join storage_repositories s on s.repository_id=r.repository_id
      where r.virtual_storage='ha-repositories' and r.relative_path='{logical}.git' order by s.storage"""
    rows=[row.split('|') for row in pg(n,'praefect_production',q).splitlines()]
    if not rows or len(rows[0])!=5:raise ValueError('Missing repository generations')
    path,primary,generation=rows[0][:3]
    if primary not in [f'gitaly-{i}' for i in args.nodes]:raise ValueError('Elected primary not on a surviving node')
    parts=PurePosixPath(path)
    if parts.is_absolute() or '..' in parts.parts or not path.startswith('@cluster/'):
        raise ValueError('Unexpected physical path')
    generations={r[3]:r[4] for r in rows}
    assignments=pg(n,'praefect_production',f"select storage from repository_assignments where virtual_storage='ha-repositories' and relative_path='{logical}.git' order by storage").splitlines()
    if assignments != ['gitaly-1','gitaly-2','gitaly-3']:
        raise ValueError('Three distinct Gitaly nodes must be assigned')
    for i in args.nodes:
        proxy=guest(i,'sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdzrepo_praefect --filter health=healthy')
        if not proxy.isalnum():
            raise ValueError(f'VM {170+i}: its Praefect instance is not ready')
        if generations.get(f'gitaly-{i}') != generation:
            raise ValueError(f'VM {170+i} has not yet replicated generation {generation}')
        command=f'id=$(sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdzrepo_gitaly-{i} --filter health=healthy); test -n "$id" && sudo -n docker exec -u git "$id" /opt/gitlab/embedded/bin/git --git-dir '+shlex.quote('/var/opt/gitlab/git-data/repositories/'+path)+' rev-parse --verify refs/heads/ha-proof'
        if guest(i,command)!=expected: raise ValueError(f'VM {170+i}: branch head differs')
    print(json.dumps(dict(storage='ha-repositories',primary=primary,generation=int(generation),sha=expected,verified_vms=[170+i for i in args.nodes])))

deadline=time.monotonic()+args.wait
while True:
    try:
        verify()
        break
    except (ValueError,subprocess.SubprocessError) as err:
        if time.monotonic()>=deadline: raise
        time.sleep(3)
