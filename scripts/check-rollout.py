#!/usr/bin/env python3
"""Sample both applications from all three Teleport gateways during a release command."""
import json
import os
import signal
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
known = root.parent / "bdz_basynya/ansible/vault/teleport-known_hosts"
probe = root / "scripts/ha-checks/gateway-samples.py"
ssh = ["ssh", "-i", str(Path.home() / ".ssh/univ"), "-o", "BatchMode=yes", "-o",
       "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=6",
       "-o", f'UserKnownHostsFile="{known}"']
if len(sys.argv) < 2:
    sys.exit("Usage: check-rollout.py COMMAND [ARG ...]")
cache = root / "ansible/.cache"
cache.mkdir(exist_ok=True)
directory = Path(tempfile.mkdtemp(prefix="rolling-", dir=cache))
processes = []
files = []
try:
    for n in (1, 2, 3):
        jump = shlex.join([*ssh, "-W", "%h:%p", f"serv{n}"])
        path = directory / f"gw{n}.jsonl"
        with probe.open() as src, path.open("w") as out, path.with_suffix(".stderr").open("w") as err:
            processes.append(subprocess.Popen([*ssh, "-o", "ProxyCommand=" + jump, f"ubuntu@10.61.0.3{n}",
                                               "python3 -u - 43200"], stdin=src, stdout=out, stderr=err))
        files.append(path)
    for _ in range(60):
        if any(p.poll() is not None for p in processes):
            sys.exit("A gateway probe exited before deployment")
        if all(p.stat().st_size for p in files):
            break
        time.sleep(1)
    if not all(p.stat().st_size and json.loads(p.read_text().splitlines()[-1])[2:] == ["ok", "ok"] for p in files):
        sys.exit("Initial GitLab/Grafana probes failed")
    start = time.time()
    # Monitor receipt on the controller's monotonic clock. NTP offsets on a
    # gateway must not turn a successful HTTP response into a stale probe.
    last_seen = {p: (p.stat().st_size, time.monotonic()) for p in files}
    watch = [path.open() for path in files]
    with subprocess.Popen(sys.argv[1:], start_new_session=True) as result:
        while result.poll() is None:
            reason = None
            for sampler, path, stream in zip(processes, files, watch):
                size, seen_at = last_seen[path]
                current_size = path.stat().st_size
                if current_size != size:
                    last_seen[path] = current_size, time.monotonic()
                elif time.monotonic() - seen_at > 12:
                    reason = "no gateway samples received for 12 seconds"
                if sampler.poll() is not None:
                    reason = f"gateway sampler exited with status {sampler.returncode}"
                while line := stream.readline():
                    if not line.endswith("\n"):
                        stream.seek(stream.tell() - len(line))
                        break
                    if json.loads(line)[2:] != ["ok", "ok"]:
                        reason = "failed HTTP probe"
                if reason:
                    print(f"{path.name}: stopping release: {reason}", flush=True)
                    os.killpg(result.pid, signal.SIGTERM)
                    break
            if reason:
                break
            time.sleep(1)
    for stream in watch:
        stream.close()
    finish = time.time()
    time.sleep(5)
finally:
    for process in processes:
        process.terminate()
    for process in processes:
        process.wait()

passed = True
for path in files:
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    failures = sum(row[2:] != ["ok", "ok"] for row in rows)
    gap = max((b[0] - a[1] for a, b in zip(rows, rows[1:])), default=0)
    covered = rows[0][0] <= start and rows[-1][1] >= finish and gap < 6
    print(f"{path.name}: {len(rows)} paired probes, {failures} failed, full interval={covered}")
    passed = passed and covered and failures == 0
print("Evidence:", directory)
sys.exit(result.returncode or int(not passed))
