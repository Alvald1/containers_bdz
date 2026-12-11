"""One-time lossless handoff from the existing Redis on 6379 to a synced Valkey."""
from pathlib import Path
import subprocess
import sys
import time
import uuid

cli = "/usr/local/sbin/bdz-valkey"
peers = ("10.61.10.11", "10.61.20.11", "10.61.30.11")
source = sys.argv[1]
if source not in peers:
    sys.exit("Unknown source address")


def call(host, port, *args):
    return subprocess.check_output([cli, "-h", host, "-p", str(port), *args],
                                   text=True, timeout=15).strip()


def info(host, port):
    return dict(row.split(":", 1) for row in call(host, port, "INFO", "replication").splitlines()
                if row and not row.startswith("#"))


def current(host):
    return call(host, 26379, "SENTINEL", "get-master-addr-by-name", "bdz-gitlab").splitlines()


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait(test, seconds, message):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := test():
            return result
        time.sleep(0.5)
    raise RuntimeError(message)


check(any(p.stat().st_size > 0 for p in Path("/srv/bdz-ha/gitlab/backend-data/redis").glob("pre-valkey-migration-*.rdb")),
      "Missing pre-migration RDB snapshot on the source")
for peer in peers:
    check(current(peer) == [source, "6379"], "Unexpected initial Sentinel master")
    check(call(peer, 26379, "SENTINEL", "ckquorum", "bdz-gitlab").startswith("OK 3 usable"), "Missing voter")
    r = info(peer, 6380)
    check(r["role"] == "slave" and r["master_host"] == source and r["master_link_status"] == "up"
          and r["master_sync_in_progress"] == "0", "Initial replica not synchronized")
check(info(source, 6379)["connected_slaves"] == "3", "Source must have three replicas")
# Prepare the current primary to become a replica. Its auth never leaves the container.
subprocess.run(["docker", "exec", "bdz-gitlab-backend", "sh", "-ec",
                'export REDISCLI_AUTH="$(cat /run/secrets/redis_auth)"; '
                'printf %s "$REDISCLI_AUTH" | /opt/gitlab/embedded/bin/redis-cli -e -x CONFIG SET masterauth >/dev/null'],
               check=True, timeout=10)
marker = "bdz:valkey:handoff:" + uuid.uuid4().hex
check(call(source, 6379, "SET", marker, "verified", "EX", "86400") == "OK", "Source write failed")
# Expiring pause also recovers the source if preflight fails before the election.
check(call(source, 6379, "CLIENT", "PAUSE", "300000", "WRITE") == "OK", "Could not freeze writes")
started = False
try:
    barrier = int(info(source, 6379)["master_repl_offset"])
    wait(lambda: all(int(info(p, 6380)["slave_repl_offset"]) >= barrier and
                     call(p, 6380, "GET", marker) == "verified" for p in peers),
         30, "A replica did not reach the frozen source offset")
    check(call(source, 6379, "CONFIG", "SET", "replica-priority", "0") == "OK", "Cannot exclude legacy replica")
    check(call(source, 26379, "SENTINEL", "FAILOVER", "bdz-gitlab") == "OK", "Election request failed")
    started = True
    def elected():
        endpoints = [current(p) for p in peers]
        host, port = endpoints[0]
        if all(e == endpoints[0] for e in endpoints) and port == "6380" and host in peers:
            return host
        return None
    primary = wait(elected, 90, "Sentinels did not agree on the new master")
    check(call(primary, 6380, "GET", marker) == "verified", "Missing migration marker")
    # Retire the frozen writer before removing the write fence. No data directory is removed.
    subprocess.run(["docker", "exec", "bdz-gitlab-backend", "gitlab-ctl", "stop", "redis"],
                   timeout=45, check=True)
    wait(lambda: all(info(p, 6380)["master_link_status"] == "up" and info(p, 6380)["master_host"] == primary
                     for p in peers if p != primary), 90, "Valkey replicas failed to follow primary")
    check(call(primary, 6380, "SET", marker, "after", "EX", "86400") == "OK", "New primary rejected write")
    wait(lambda: all(call(p, 6380, "GET", marker) == "after" for p in peers), 20, "Replicated write failed")
    print(f"Frozen offset {barrier} on three replicas; writable Valkey master {primary}:6380; marker {marker}")
finally:
    if not started:
        call(source, 6379, "CLIENT", "UNPAUSE")
