"""Stop only the current primary's Valkey and Sentinel; exercise GitLab before rejoining it."""
import argparse
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import time
import uuid

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--execute", action="store_true", required=True)
args = parser.parse_args()
if not __debug__:
    sys.exit("Run without -O so that verification remains enabled")
root = Path(__file__).resolve().parents[2]
cfg = root.parent / "bdz_basynya/ansible/vault/workload-ssh.conf"
known = root / "ansible/.cache/proxmox-known-hosts"
addresses = {f"10.61.{10*i}.11": i for i in (1, 2, 3)}


def run(i, command, timeout=30):
    return subprocess.check_output(["ssh", "-F", str(cfg), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                                    "-o", f'UserKnownHostsFile="{known}"', "-J", f"leaf0{i}",
                                    f"bdz@10.61.{10*i}.11", command], text=True, timeout=timeout).strip()


def db(i, *command):
    return run(i, shlex.join(["sudo", "-n", "/usr/local/sbin/bdz-valkey", *command]))


def observed(i):
    host, port = db(i, "-p", "26379", "SENTINEL", "get-master-addr-by-name", "bdz-gitlab").splitlines()
    if host not in addresses or port != "6380":
        raise RuntimeError("Unexpected elected master")
    return addresses[host]


def gitlab(stage, node):
    subprocess.run([sys.executable, str(root/"scripts/ha-checks/acceptance.py"), stage, str(node),
                    "--label", "valkey-primary-down"], check=True, timeout=240)


old = observed(1)
survivors = [i for i in (1, 2, 3) if i != old]
for i in [old, *survivors]:
    assert observed(i) == old and db(i, "-p", "26379", "SENTINEL", "ckquorum", "bdz-gitlab").startswith("OK 3 usable")
key = "bdz:valkey:failover:" + uuid.uuid4().hex
assert db(old, "master", "SET", key, "before", "EX", "3600") == "OK"
for i in survivors:
    assert db(i, "-p", "6380", "GET", key) == "before"
gitlab("check-session", 1)
signal.signal(signal.SIGTERM, lambda *_: sys.exit("Interrupted"))
try:
    run(old, "sudo -n systemctl stop bdz-valkey@sentinel && sudo -n systemctl stop bdz-valkey@server")
    offline = time.monotonic()
    inactive = "systemctl is-active bdz-valkey@server bdz-valkey@sentinel || true"
    assert run(old, inactive).splitlines() == ["inactive", "inactive"]
    print(f"VM {170+old}: former master and its Sentinel are stopped", flush=True)
    elected_at = None
    written = False
    while time.monotonic() - offline < 120:
        current = [observed(i) for i in survivors]
        if current[0] == current[1] and current[0] in survivors:
            if elected_at is None:
                elected_at = time.monotonic()
            try:
                assert db(current[0], "-p", "6380", "GET", key) == ("after" if written else "before")
                if db(current[0], "-p", "6380", "SET", key, "after", "EX", "3600") == "OK":
                    written = True
                    other, = (i for i in survivors if i != current[0])
                    if db(other, "-p", "6380", "GET", key) == "after":
                        break
            except subprocess.CalledProcessError:
                pass  # The promoted server waits for a connected replica before accepting writes.
        time.sleep(0.5)
    else:
        raise TimeoutError("Election or replicated write did not finish")
    print(f"VM {170+current[0]} elected by +{elected_at-offline:.1f}s; replicated write by +{time.monotonic()-offline:.1f}s", flush=True)
    gitlab("check-session", 1)
    gitlab("probe", survivors[0])
    assert run(old, inactive).splitlines() == ["inactive", "inactive"]
finally:
    run(old, "sudo -n systemctl start bdz-valkey@server bdz-valkey@sentinel")
    print(f"VM {170+old}: server and Sentinel started", flush=True)
