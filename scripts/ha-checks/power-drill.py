"""Stop one explicitly named lab VM, test the degraded cluster, and restore the VM."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlsplit
import shlex
import signal
import subprocess
import sys
import time

def stop_on_term(signum, frame):
    raise SystemExit(128 + signum)

signal.signal(signal.SIGTERM, stop_on_term)

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("vmid", type=int, choices=[171, 172, 173])
parser.add_argument("--neighbors", type=Path, required=True, help="Pre-migration Proxmox neighbor snapshot")
parser.add_argument("--wait-minutes", type=int, default=0, choices=range(0, 31), metavar="N",
                    help="Wait for the previous VM to rejoin before running preflight")
parser.add_argument("--gitaly", action="store_true", help="Check project storage generations and actual Git SHAs on the live nodes")
parser.add_argument("--execute", action="store_true", help="Power down the VM after all preflight checks pass")
args = parser.parse_args()
here = Path(__file__).resolve().parent
root = here.parents[1]
vault = root.parent / "bdz_basynya/ansible/vault"
ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", "-o", "StrictHostKeyChecking=yes"]
cfg = ["-F", str(vault / "workload-ssh.conf")]
target = args.vmid - 170
nodes = (1, 2, 3)
survivors = [i for i in nodes if i != target]
expected = json.loads(args.neighbors.read_text())

def run(argv, *, timeout=60, **kwargs):
    return subprocess.check_output(argv, timeout=timeout, text=True, **kwargs).strip()

def hyper(i, command):
    return run([*ssh, *cfg, f"serv{i}", command], timeout=100)

def guest(i, command, **kwargs):
    known = root / "ansible/.cache/proxmox-known-hosts"
    return run([*ssh, *cfg, "-o", f'UserKnownHostsFile="{known}"', "-J", f"leaf0{i}",
                f"bdz@10.61.{10*i}.11", command], **kwargs)

def gateway(i):
    known = vault / "teleport-known_hosts"
    identity = ["-i", str(Path.home()/".ssh/univ"), "-o", "IdentitiesOnly=yes"]
    jump = shlex.join([*ssh, *identity, "-o", f'UserKnownHostsFile="{known}"', "-W", "%h:%p", f"serv{i}"])
    return [*ssh, *identity,
            "-o", f'UserKnownHostsFile="{known}"', "-o", "ProxyCommand=" + jump, f"ubuntu@10.61.0.3{i}"]

def neighbor_check(i):
    snapshot = expected[str(i)]
    guests = {row[0]: [row[1], row[2], row[-1]] for line in hyper(i, "sudo -n qm list").splitlines()[1:]
              if (row := line.split())}
    key = str(170 + i)
    assert guests.pop(key)[:2] == [f"containers-bdz-manager-{i}", "running"]
    assert guests == snapshot["existing"], f"Neighbor VM list, PID or status changed on serv{i}"
    paths = ["/etc/pve/qemu-server/" + name + ".conf" for name in sorted(guests)]
    assert hyper(i, "sudo -n sha256sum " + " ".join(paths)) == snapshot["hashes"].strip()

def swarm_and_postgres(live):
    nodes_json = guest(live[0], "sudo -n docker node ls --format '{{json .}}'")
    sw = [json.loads(row) for row in nodes_json.splitlines()]
    healthy = [r for r in sw if r["Status"] == "Ready" and r["ManagerStatus"] in ("Leader", "Reachable")]
    assert len(healthy) == len(live) and sum(r["ManagerStatus"] == "Leader" for r in healthy) == 1
    roles = []
    for i in live:
        cid = guest(i, f"sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdz_postgres-{i}")
        assert len(cid.splitlines()) == 1 and cid.isalnum()
        sql = "select pg_is_in_recovery(), (select count(*) from pg_stat_replication where state='streaming'), (select count(*) from pg_stat_replication where sync_state in ('sync','quorum'))"
        result = guest(i, f"sudo -n docker exec --user postgres {cid} psql -X -At -U postgres -d postgres -c " + shlex.quote(sql))
        role, streaming, synchronous = result.split("|")
        roles.append(role)
        if role == "f":
            assert int(streaming) == len(live) - 1 and int(synchronous) >= 1, result
    assert sorted(roles) == ["f"] + ["t"] * (len(live)-1)

def check_storage_and_agents(live):
    owners = []
    for i in live:
        resource, = json.loads(guest(i, "sudo -n drbdsetup status --json bdz-ha"))
        assert resource["devices"][0]["quorum"] and resource["devices"][0]["disk-state"] == "UpToDate"
        peers = [p for p in resource["connections"] if p["connection-state"] == "Connected"]
        assert len(peers) == len(live)-1 and all(p["peer_devices"][0]["peer-disk-state"] == "UpToDate" for p in peers)
        if resource["role"] == "Primary":
            owners.append(i)
        agent = guest(i, "sudo -n docker exec bdz-security-agent-1 cat /var/ossec/var/run/wazuh-agentd.state")
        assert "status='connected'" in agent
        assert guest(i, "sudo -n docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab --filter health=healthy"), f"GitLab on VM {170+i} is starting"
    owner, = owners
    return owner

def repository_copies(live, wait=0):
    if args.gitaly:
        print(run([sys.executable, str(here/"repository-copies.py"), *map(str,live), "--wait", str(wait)], timeout=wait+90),flush=True)

def all_healthy():
    for i in nodes:
        neighbor_check(i)
    swarm_and_postgres(nodes)
    owner = check_storage_and_agents(nodes)
    repository_copies(nodes)
    if args.gitaly:
        hostnames = " ".join(f"containers-bdz-manager-{i}" for i in nodes)
        guest(owner, "sudo -n python3 /opt/containers-bdz/observability-ha/verify-history.py " + hostnames)

def check_public_login():
    ca = vault / "teleport-proxy-tls/ca.pem"
    for service in ("gitlab", "grafana"):
        host = service + ".teleport.gribovka.ru"
        headers = run(["curl", "--silent", "--show-error", "--noproxy", "*", "--max-time", "10",
                       "--cacert", str(ca), "--output", "/dev/null", "--write-out", "%{http_code} %{redirect_url}",
                       "https://" + host + "/"])
        status, location = headers.split(" ", 1)
        dest = urlsplit(location)
        assert status in ("302", "303", "307") and dest.scheme == "https" and dest.hostname == "teleport.gribovka.ru", host

def session(stage):
    return run([sys.executable, str(here/"acceptance.py"), stage, str(survivors[0]),
                "--label", f"vm-{args.vmid}"], timeout=130)

def redis_marker(owner, write=False):
    key = f"bdz:ha-probe:{args.vmid}:{stamp}"
    operation = f"SET {key} {stamp} EX 3600" if write else f"GET {key}"
    shell = 'export REDISCLI_AUTH="$(cat /run/secrets/redis_auth)"; exec /opt/gitlab/embedded/bin/redis-cli --raw -h 127.0.0.1 ' + operation
    command = ("if sudo -n test -f /etc/bdz-ha-valkey/clients-enabled; then "
               "sudo -n /usr/local/sbin/bdz-valkey master " + operation +
               "; else sudo -n docker exec bdz-gitlab-backend sh -ec " + shlex.quote(shell) + "; fi")
    result = guest(owner, command)
    assert result == ("OK" if write else stamp), "Replicated Redis marker mismatch"

def check_while_down(stopped):
    deadline = time.monotonic() + 180
    while True:
        try:
            owner = check_storage_and_agents(survivors)
            swarm_and_postgres(survivors)
            break
        except (AssertionError, ValueError, subprocess.SubprocessError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(3)
    check_public_login()
    redis_marker(owner)
    # A sign-in page can answer before Redis sessions recover. Reuse exactly the
    # pre-outage cookie for every attempt; a new login would hide a lost session.
    session_deadline = time.monotonic() + 120
    while True:
        try:
            print(session("check-session"), flush=True)
            break
        except subprocess.CalledProcessError:
            if time.monotonic() >= session_deadline:
                raise
            time.sleep(3)
    args_history = " ".join(f"containers-bdz-manager-{i}" for i in survivors)
    history = f"sudo -n python3 /opt/containers-bdz/observability-ha/verify-history.py --after {int(stopped)+1} {args_history}"
    for attempt in range(10):
        try:
            print(guest(owner, history), flush=True)
            break
        except subprocess.CalledProcessError:
            if attempt == 9:
                raise
            time.sleep(8)
    for i in survivors:
        cmd = [sys.executable, str(here/"acceptance.py"), "probe", str(i), "--label", f"vm-{args.vmid}-down-via-{i}"]
        print(run(cmd, timeout=240), flush=True)
    repository_copies(survivors, 100)
    assert hyper(target, f"sudo -n qm status {args.vmid}") == "status: stopped"

if not __debug__:
    sys.exit("Run without Python optimization to keep acceptance assertions enabled")
deadline = time.monotonic() + 60 * args.wait_minutes
while True:
    try:
        all_healthy()
        break
    except (AssertionError, ValueError, subprocess.SubprocessError) as error:
        if time.monotonic() >= deadline:
            raise
        print("Waiting for all three nodes:", type(error).__name__, str(error)[:140], flush=True)
        time.sleep(10)
stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
out = root / "ansible/.cache/ha-acceptance" / f"drill-{args.vmid}-{stamp}"
out.mkdir(parents=True, mode=0o700)
monitors = []
code = (here/"gateway-samples.py").read_text()
try:
    for i in nodes:
        with (out / f"gw0{i}.jsonl").open("w") as stream:
            process = subprocess.Popen([*gateway(i), "python3 -u -c " + shlex.quote(code) + " 600"], stdout=stream)
        monitors.append(process)
    if args.gitaly:
        with (out / "git-ssh.jsonl").open("w") as stream:
            monitors.append(subprocess.Popen([sys.executable, "-u", str(here/"git-read-samples.py")], stdout=stream))
    def samples(i):
        return [json.loads(line) for line in (out/f"gw0{i}.jsonl").read_text().splitlines() if line.endswith("]")]
    def stable_since(t):
        result = []
        for i in nodes:
            rows = [r for r in samples(i) if r[0] >= t]
            if len(rows) < 3 or any(r[2:] != ["ok", "ok"] for r in rows[-3:]):
                return False
            result.append(rows[-3][1])
        return max(result)
    def wait_stable(t, deadline):
        while time.time() < deadline:
            if any(p.poll() is not None for p in monitors):
                raise RuntimeError("Gateway recorder exited early")
            if stable := stable_since(t):
                return stable
            time.sleep(1)
        raise TimeoutError("Three successful consecutive samples from all gateways were not observed")
    wait_stable(0, time.time()+30)
    print("Preflight passed:", args.vmid, out, flush=True)
    if args.execute:
        before_owner = check_storage_and_agents(nodes)
        redis_marker(before_owner, write=True)
        redis_marker(before_owner)
        if args.gitaly:
            # Confirm this particular pre-outage entry reached both replicas.
            for i in nodes:
                key = f"bdz:ha-probe:{args.vmid}:{stamp}"
                for attempt in range(10):
                    if guest(i, "sudo -n /usr/local/sbin/bdz-valkey -h 127.0.0.1 -p 6380 GET " + key) == stamp:
                        break
                    if attempt == 9:
                        raise ValueError(f"VM {170+i}: pre-outage Valkey marker is missing")
                    time.sleep(1)
            rows = (out/"git-ssh.jsonl").read_text().splitlines()
            assert rows and len(json.loads(rows[-1])[2]) == 40, "Git SSH preflight failed"
        print(session("open-session"), flush=True)
        print(session("check-session"), flush=True)
        stopped = time.time()
        try:
            hyper(target, f"sudo -n qm stop {args.vmid} --timeout 40")
            assert hyper(target, f"sudo -n qm status {args.vmid}") == "status: stopped"
            taken_offline = time.time()
            print("VM stopped", int(taken_offline), flush=True)
            # Routing convergence and health checks can lag the first successful response.
            time.sleep(20)
            stable = wait_stable(taken_offline, time.time()+210)
            check_while_down(taken_offline)
            confirmed = time.time()
            wait_stable(confirmed, confirmed + 30)
            (out/"times.json").write_text(json.dumps(dict(command=stopped, offline=taken_offline,
                gateways_healthy=stable, transactions_verified=confirmed)))
            print("Transactions and all three gateways verified while powered off", flush=True)
        finally:
            for attempt in range(3):
                try:
                    if hyper(target, f"sudo -n qm status {args.vmid}") != "status: running":
                        hyper(target, f"sudo -n qm start {args.vmid}")
                    assert hyper(target, f"sudo -n qm status {args.vmid}") == "status: running"
                    print("Proxmox reports running", flush=True)
                    break
                except (AssertionError, subprocess.SubprocessError):
                    if attempt == 2:
                        raise
                    time.sleep(4)
finally:
    if args.execute and "stopped" in locals():
        try:
            session("close-session")
        except subprocess.SubprocessError:
            guest(survivors[0], "sudo -n rm -f /run/" + json.loads((root/"ansible/.cache/ha-acceptance/state.json").read_text())["slug"] + ".cookies")
    for process in monitors:
        process.terminate()
    for process in monitors:
        process.wait(timeout=10)
