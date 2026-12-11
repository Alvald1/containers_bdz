"""Measure Git reads through the normal operator tunnel. Only timing and ref IDs are emitted."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

cache=Path(__file__).resolve().parents[2]/'ansible/.cache/ha-acceptance'
state=json.loads((cache/'state.json').read_text())
ssh=['ssh','-F','/dev/null','-p','2222','-i',str(cache/'deploy'),'-o','IdentitiesOnly=yes',
     '-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=3',
     '-o','HostKeyAlias=bdz-ha-acceptance','-o',f'UserKnownHostsFile="{cache}/git_known_hosts"']
env={**os.environ,'GIT_SSH_COMMAND':shlex.join(ssh),'GIT_TERMINAL_PROMPT':'0'}
url='git@127.0.0.1:root/'+state['slug']+'.git'
while True:
    started=time.time()
    try:
        proc=subprocess.run(['git','ls-remote','--exit-code',url,'refs/heads/ha-proof'],
            env=env,capture_output=True,text=True,timeout=8)
        ref=proc.stdout.split()
        result=ref[0] if proc.returncode==0 and len(ref)==2 and re.fullmatch('[a-f0-9]{40}',ref[0]) else 'unavailable'
    except subprocess.TimeoutExpired:
        result='timeout'
    print(json.dumps([started,time.time(),result]),flush=True)
    time.sleep(max(0.1,4-time.time()+started))
