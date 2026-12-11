"""Fence writes until both replicas have reached the same offset before a planned election."""
import subprocess
import time

cli = "/usr/local/sbin/bdz-valkey"

def call(*args):
    return subprocess.check_output([cli, *args], text=True, timeout=8).strip()

def replication(host):
    report = call("-h", host, "-p", "6380", "INFO", "replication")
    return dict(row.split(":", 1) for row in report.splitlines() if row and not row.startswith("#"))

master, port = call("-p", "26379", "SENTINEL", "get-master-addr-by-name", "bdz-gitlab").splitlines()
peers = {"10.61.10.11", "10.61.20.11", "10.61.30.11"}
if master not in peers or port != "6380" or replication(master)["connected_slaves"] != "2":
    raise RuntimeError("Need one known master and two connected replicas")
if call("-h", master, "-p", port, "CLIENT", "PAUSE", "90000", "WRITE") != "OK":
    raise RuntimeError("Could not fence old master")
election_requested = False
try:
    target = int(replication(master)["master_repl_offset"])
    for _ in range(30):
        if all(int(replication(ip)["slave_repl_offset"]) >= target for ip in peers - {master}):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("Replicas did not reach the frozen offset")
    if call("-p", "26379", "SENTINEL", "FAILOVER", "bdz-gitlab") != "OK":
        raise RuntimeError("Election refused")
    election_requested = True
    for _ in range(90):
        former = replication(master)
        if former["role"] == "slave" and former["master_link_status"] == "up":
            print(f"{master} is now a synchronized replica of {former['master_host']}")
            break
        # Sentinel can postpone sending REPLICAOF to the old, still-live writer.
        # Only reparent once all three voters agree and its last replica has left.
        if former["role"] == "master" and former["connected_slaves"] == "0":
            votes = {tuple(call("-h", ip, "-p", "26379", "SENTINEL", "get-master-addr-by-name",
                                "bdz-gitlab").splitlines()) for ip in peers}
            if len(votes) == 1:
                new, new_port = votes.pop()
                if new in peers - {master} and new_port == port and replication(new)["role"] == "master":
                    call("-h", master, "-p", port, "REPLICAOF", new, port)
                    call("-h", master, "-p", port, "CLIENT", "UNPAUSE")
                    call("-h", master, "-p", port, "CONFIG", "REWRITE")
        time.sleep(1)
    else:
        raise RuntimeError("The previous writer did not rejoin")
finally:
    if not election_requested or replication(master)["role"] == "slave":
        call("-h", master, "-p", port, "CLIENT", "UNPAUSE")
