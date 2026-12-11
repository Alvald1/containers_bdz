#!/usr/bin/env python3
"""Sample local leader roles for the node exporter textfile collector."""
import json
from pathlib import Path
import socket
import subprocess
import sys


def run(*args):
    return subprocess.check_output(args, text=True, timeout=3).strip()


def task(service):
    ids = run("docker", "ps", "-q", "--filter", f"label=com.docker.swarm.service.name={service}").split()
    if len(ids) != 1:
        raise ValueError(f"Expected one running local task for {service}")
    return ids[0]


def swarm():
    status = json.loads(run("docker", "node", "inspect", "self", "--format", "{{json .ManagerStatus}}"))
    return status["Reachability"] == "reachable" and status.get("Leader", False)


def sql(database, query):
    return run("docker", "exec", "-u", "postgres", task(f"bdz_postgres-{index}"),
               "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", database, "-c", query)


def postgres():
    return sql("postgres", "SELECT NOT pg_is_in_recovery()") == "t"


def etcd():
    status = json.loads(run("docker", "exec", task(f"bdz_etcd-{index}"), "/usr/local/bin/etcdctl",
                            "endpoint", "status", "--write-out=json"))[0]["Status"]
    return status["leader"] == status["header"]["member_id"]


def valkey():
    role = run("/usr/local/sbin/bdz-valkey", "-h", "127.0.0.1", "-p", "6380", "ROLE")
    return role.splitlines()[0] == "master"


def drbd():
    return json.loads(run("drbdsetup", "status", "--json", "bdz-ha"))[0]["role"] == "Primary"


def gitaly_repositories():
    task(f"bdzrepo_gitaly-{index}")
    rows = sql("praefect_production", f"""SELECT repository_id FROM repositories
               WHERE virtual_storage = 'ha-repositories' AND "primary" = 'gitaly-{index}'""")
    return [int(row) for row in rows.splitlines()]


if __name__ == "__main__":
    index = int(socket.gethostname().split(".")[0].removeprefix("containers-bdz-manager-"))
    samples = []
    for service, probe in (("Swarm", swarm), ("PostgreSQL", postgres), ("etcd", etcd),
                           ("Valkey", valkey), ("DRBD", drbd), ("Gitaly", gitaly_repositories)):
        try:
            result = probe()
            if service == "Gitaly":
                for repo in result:
                    samples.append(f'bdz_gitaly_repository_primary{{repository_id="{repo}"}} 1\n')
                samples.append(f'bdz_gitaly_primary_repositories {len(result)}\n')
            else:
                samples.append(f'bdz_service_primary{{service="{service}"}} {int(result)}\n')
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError) as error:
            print(f"{service}: {error}", file=sys.stderr)
    tmp = Path("/var/lib/bdz-metrics/leaders.prom.tmp")
    tmp.write_text("".join(samples))
    tmp.replace(tmp.with_suffix(""))
