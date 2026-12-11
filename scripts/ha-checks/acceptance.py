"""Exercise the same private project, Git refs and attachments through any surviving manager."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

root=Path(__file__).resolve().parents[2]
parser=argparse.ArgumentParser()
parser.add_argument("stage",choices=["init","probe","remove-key","open-session","check-session","close-session","move-gitaly","select-gitaly"])
parser.add_argument("manager",choices=[1,2,3],type=int)
parser.add_argument("--label",required=True)
args=parser.parse_args()
os.umask(0o077)
data=root/"ansible/.cache/ha-acceptance"
data.mkdir(parents=True,exist_ok=True)
statefile=data/"state.json"
state=json.loads(statefile.read_text()) if statefile.exists() else {"slug":"bdz-ha-probe-"+time.strftime("%Y%m%d%H%M%S"),"uploads":[],"commits":[]}
def save():
    tmp=statefile.with_suffix(".tmp");tmp.write_text(json.dumps(state,indent=2));tmp.replace(statefile)
if not statefile.exists():
    if args.stage!="init":raise SystemExit("initialize acceptance project first")
    save()
key=data/"deploy"
if args.stage=="init" and not key.exists():
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-C",state["slug"],"-f",str(key)],check=True)
cfg=Path.home()/"Documents/ChatGPT/bdz_basynya/ansible/vault/workload-ssh.conf"
kh=root/"ansible/.cache/proxmox-known-hosts"
i=args.manager;guest=f"bdz@10.61.{10*i}.11"
ssh=["ssh","-o","ConnectTimeout=6","-o","BatchMode=yes","-F",str(cfg),"-o",f'UserKnownHostsFile="{kh}"',"-J",f"leaf0{i}"]
def cmd(argv,**kwargs):return subprocess.check_output(argv,**kwargs)
subprocess.run(ssh+[guest,"umask 077; cat > /tmp/"+state["slug"]+".py"],input=Path(__file__).with_name("gitlab-api.py").read_bytes(),check=True)
if args.stage not in ("init","probe"):
    req={}
else:
    req={"previous":state["uploads"], "key":key.with_suffix(".pub").read_text().strip()}
out=json.loads(cmd(ssh+[guest,"sudo -n python3 /tmp/"+state["slug"]+".py "+args.stage+" "+state["slug"]],input=json.dumps(req).encode(),timeout=220 if args.stage=="move-gitaly" else 100))
if args.stage not in ("init","probe"):
    if args.stage == "remove-key":
        # A re-created deploy key has a different GitLab ID. Reusing the keypair
        # can match obsolete authorized_keys entries on another SSH replica.
        key.unlink(missing_ok=True)
        key.with_suffix(".pub").unlink(missing_ok=True)
    print("Completed", args.stage, out);exit()
state["uploads"].append(out["upload"]);save()
if "hostkey" not in state:
    remote='id=$(sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab); sudo -n docker exec "$id" cat /etc/gitlab/ssh_host_ed25519_key.pub'
    parts=cmd(ssh+[guest,remote],text=True).split()
    if parts[0]!="ssh-ed25519":raise RuntimeError("Missing canonical Git SSH public key")
    state["hostkey"]=" ".join(parts[:2]);save()
git_hosts=data/"git_known_hosts";git_hosts.write_text("bdz-ha-acceptance "+state["hostkey"]+"\n")
proxy=shlex.join(ssh+["-W","127.0.0.1:2222",guest])
git_ssh=["ssh","-F","/dev/null","-i",str(key),"-o","IdentitiesOnly=yes","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10","-o","HostKeyAlias=bdz-ha-acceptance","-o",f'UserKnownHostsFile="{git_hosts}"',"-o","ProxyCommand="+proxy]
env={**os.environ,"GIT_SSH_COMMAND":shlex.join(git_ssh),"GIT_TERMINAL_PROMPT":"0"}
branch="ha-proof"
with tempfile.TemporaryDirectory(dir=data) as tmp:
    repo=Path(tmp)/"source";verify=Path(tmp)/"verify";url="git@bdz-ha-acceptance:"+out["project"]+".git"
    def git(*args,cwd=repo):return cmd(["git",*args],cwd=cwd,env=env,text=True,timeout=60).strip()
    git("clone","--quiet",url,str(repo),cwd=tmp)
    if state["commits"]:
        git("checkout","-q",branch)
        for sha in state["commits"]:git("merge-base","--is-ancestor",sha,"HEAD")
    else:git("checkout","-q","-b",branch)
    with (repo/"ha-check.txt").open("a") as f:f.write(f"{args.label} via manager-{i} {out['upload']['sha256']}\n")
    git("add","ha-check.txt");git("-c","user.name=BDZ HA acceptance","-c","user.email=ha-probe@example.invalid","commit","-qm",args.label)
    sha=git("rev-parse","HEAD");git("push","--quiet","origin",branch)
    git("clone","--quiet","--branch",branch,url,str(verify),cwd=tmp)
    assert git("rev-parse","HEAD",cwd=verify)==sha
    assert (verify/"ha-check.txt").read_bytes()==(repo/"ha-check.txt").read_bytes()
    state["commits"].append(sha)
    state.setdefault("checks", []).append({"label": args.label, "manager": i, "commit": sha,
        "attachment_sha256": out["upload"]["sha256"], "completed_at": time.time()})
    save()
print(json.dumps({"project":out["project"],"label":args.label,"manager":i,"verified_commits":len(state["commits"]),"sha":sha,"verified_uploads":len(state["uploads"])},ensure_ascii=False))
