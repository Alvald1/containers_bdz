#!/usr/bin/env python3
"""Measure GitLab and Grafana independently on three gateways during a release."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import time

root = Path(__file__).resolve().parents[1]
known = root.parent / "bdz_basynya/ansible/vault/teleport-known_hosts"
probe = root / "scripts/ha-checks/gateway-samples.py"
ssh = ["ssh", "-i", str(Path.home() / ".ssh/univ"), "-o", "BatchMode=yes", "-o",
       "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=6",
       "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
       "-o", f'UserKnownHostsFile="{known}"']
if len(sys.argv) < 2:
    sys.exit("Usage: check-rollout.py COMMAND [ARG ...]")
cache = root / "ansible/.cache"
cache.mkdir(exist_ok=True)
directory = Path(tempfile.mkdtemp(prefix="rolling-", dir=cache))
print("Evidence:", directory, flush=True)
samplers = []
counts = {(n, svc): 0 for n in (1, 2, 3) for svc in ("gitlab", "grafana")}


def receive():
    for n, sampler, stream in samplers:
        if sampler.poll() is not None:
            raise RuntimeError(f"gw{n}: sampler exited with status {sampler.returncode}")
        while True:
            position = stream.tell()
            line = stream.readline()
            if not line.endswith("\n"):
                stream.seek(position)
                break
            _, _, service, status, elapsed = json.loads(line)
            counts[n, service] += 1
            if status != "ok":
                raise RuntimeError(f"gw{n} {service}: {status} after {elapsed:.3f}s")


def stop(process):
    if process.poll() is None:
        process.terminate()
    process.wait()


failed = False
release_status = 1
with ExitStack() as cleanup:
    try:
        for n in (1, 2, 3):
            jump = shlex.join([*ssh, "-W", "%h:%p", f"serv{n}"])
            path = directory / f"gw{n}.jsonl"
            with probe.open() as src, path.open("w") as out, path.with_suffix(".stderr").open("w") as err:
                proc = subprocess.Popen([*ssh, "-o", "ProxyCommand=" + jump, f"ubuntu@10.61.0.3{n}",
                                         "python3 -u - --rollout"], stdin=src, stdout=out, stderr=err)
            cleanup.callback(stop, proc)
            samplers.append((n, proc, cleanup.enter_context(path.open())))
        while min(counts.values()) == 0:
            receive()
            time.sleep(0.2)
        with subprocess.Popen(sys.argv[1:], start_new_session=True) as release:
            try:
                while release.poll() is None:
                    receive()
                    time.sleep(0.5)
            finally:
                if release.poll() is None:
                    os.killpg(release.pid, signal.SIGTERM)
        release_status = release.returncode
        receive()
        # Two further completions include a request started after the command ended,
        # even if the request in flight at the boundary takes a long time.
        final_counts = {key: count + 2 for key, count in counts.items()}
        while any(counts[key] < target for key, target in final_counts.items()):
            receive()
            time.sleep(0.2)
    except RuntimeError as error:
        print("Stopped:", error, flush=True)
        failed = True

for n, _, _ in samplers:
    rows = [json.loads(line) for line in (directory / f"gw{n}.jsonl").read_text().splitlines() if line.endswith("]")]
    for service in ("gitlab", "grafana"):
        samples = [r for r in rows if r[2] == service]
        errors = sum(r[3] != "ok" for r in samples)
        gap = max((b[0] - a[1] for a, b in zip(samples, samples[1:])), default=0)
        longest = max((r[4] for r in samples), default=0)
        print(f"gw{n} {service}: {len(samples)} samples, {errors} errors, max {longest:.3f}s, gap {gap:.3f}s")
        failed |= not samples or errors > 0 or gap >= 6
sys.exit(release_status or int(failed))
