"""Verify three Sentinel views and write/read the same short-lived key on all local disks."""
import json
import subprocess
import time
import uuid

cli = "/usr/local/sbin/bdz-valkey"
peers = ("10.61.10.11", "10.61.20.11", "10.61.30.11")


def call(ip, port, *args):
    return subprocess.check_output([cli, "-h", ip, "-p", str(port), *args],
                                   text=True, timeout=10).strip()


def info(ip, section):
    return dict(line.split(":", 1) for line in call(ip, 6380, "INFO", section).splitlines()
                if line and not line.startswith("#"))


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


views = []
for ip in peers:
    quorum = call(ip, 26379, "SENTINEL", "ckquorum", "bdz-gitlab")
    require(quorum.startswith("OK 3 usable"), f"Incomplete quorum on {ip}")
    view = call(ip, 26379, "SENTINEL", "master", "bdz-gitlab").splitlines()
    view = dict(zip(view[::2], view[1::2]))
    require(view["num-other-sentinels"] == "2" and view["flags"] == "master",
            f"Unexpected Sentinel topology on {ip}")
    require(view["port"] == "6380" and view["quorum"] == "2", f"Unexpected endpoint or quorum on {ip}")
    # A CLI --rdb backup briefly registers as a replication client at 127.0.0.1:0.
    # Sentinel may retain that disconnected record after the snapshot is complete.
    reported = json.loads(subprocess.check_output([cli, "-h", ip, "-p", "26379", "-3", "--json",
                                                  "SENTINEL", "replicas", "bdz-gitlab"], text=True, timeout=10))
    replicas = set()
    for entry in reported:
        if isinstance(entry, list):
            entry = dict(zip(entry[::2], entry[1::2]))
        flags = entry["flags"].split(",")
        if entry["ip"] == "127.0.0.1" and str(entry["port"]) == "0" and "disconnected" in flags:
            continue
        require(str(entry["port"]) == "6380" and "slave" in flags and
                not {"s_down", "o_down", "disconnected"}.intersection(flags), f"Unhealthy replica seen by {ip}")
        replicas.add(entry["ip"])
    require(replicas == set(peers) - {view["ip"]}, f"Unexpected replicas seen by {ip}")
    views.append(view["ip"])
require(len(set(views)) == 1 and views[0] in peers, "Sentinels disagree")
master = views[0]
for ip in peers:
    server = info(ip, "server")
    require(server["server_name"] == "valkey", f"Not a Valkey process on {ip}")
    r = info(ip, "replication")
    if ip == master:
        require(r["role"] == "master" and r["connected_slaves"] == "2", "Master lacks two replicas")
    else:
        require(r["role"] == "slave" and r["master_host"] == master and r["master_link_status"] == "up"
                and r["master_sync_in_progress"] == "0", f"Unhealthy replica on {ip}")
    persistence = info(ip, "persistence")
    require(persistence["aof_enabled"] == "1" and persistence["aof_last_write_status"] == "ok", "AOF unavailable")
    print(ip, server["valkey_version"], r["role"], "AOF OK")
key = "bdz:valkey:verify:" + uuid.uuid4().hex
require(call(master, 6380, "SET", key, "checked", "EX", "600") == "OK", "Master refused write")
deadline = time.monotonic() + 15
while not all(call(ip, 6380, "GET", key) == "checked" for ip in peers):
    if time.monotonic() > deadline:
        raise RuntimeError("Write not visible on all three nodes")
    time.sleep(0.3)
print("One writable master, two current replicas, three Sentinel voters, replicated write verified")
