#!/usr/bin/env python3
"""Apply one service spec at a time on an existing HA stack."""
import json
from pathlib import Path
import subprocess
import sys
import time

import yaml


def docker(*args, **kwargs):
    return subprocess.check_output(["docker", *args], text=True, timeout=30, **kwargs).strip()


def local(service):
    ids = docker("ps", "-q", "--filter", "label=com.docker.swarm.service.name=" + service).split()
    if len(ids) != 1:
        raise ValueError(f"Expected one running local task of {service}")
    return ids[0]


def patroni():
    data = docker("exec", local("bdz_postgres-1"), "curl", "-fsS", "--max-time", "3",
                  "http://127.0.0.1:8008/cluster")
    members = json.loads(data)["members"]
    roles = {m["role"]: m["name"] for m in members}
    if (len(members) != 3 or set(roles) != {"leader", "sync_standby", "replica"}
            or any(m["state"] != ("running" if m["role"] == "leader" else "streaming")
                   for m in members)):
        raise ValueError("Waiting for one primary and two streaming standbys")
    return roles


def ready(stack, name):
    if stack == "bdz" and name.startswith("postgres-"):
        return patroni()
    if stack == "bdz" and name.startswith("etcd-"):
        endpoints = ",".join(f"http://etcd-{n}:2379" for n in (1, 2, 3))
        docker("exec", local("bdz_etcd-1"), "/usr/local/bin/etcdctl", "--endpoints=" + endpoints,
               "--command-timeout=5s", "endpoint", "health", stderr=subprocess.DEVNULL)
    if stack == "bdzrepo":
        docker("exec", local("bdzrepo_praefect"), "/opt/gitlab/embedded/bin/praefect",
               "-config", "/var/opt/gitlab/praefect/config.toml", "dial-nodes", stderr=subprocess.DEVNULL)


def wait_ready(stack, name):
    for attempt in range(90):
        try:
            return ready(stack, name)
        except (ValueError, KeyError, subprocess.CalledProcessError):
            if attempt == 89:
                raise
            time.sleep(3)


def deploy(stack, spec):
    subprocess.run(["docker", "stack", "deploy", "--resolve-image", "never", "--detach=false",
                    "-c", "-", stack], input=yaml.safe_dump(spec), text=True, stdout=subprocess.DEVNULL, check=True, timeout=1800)


def switchover(roles):
    # The Patroni password stays in the database container.
    program = """import base64, json, sys, urllib.request
from pathlib import Path
leader, candidate = sys.argv[1:]
auth = base64.b64encode(b"patroni:" + Path("/run/secrets/patroni_api_password").read_bytes().strip()).decode()
request = urllib.request.Request("http://" + leader + ":8008/switchover",
    json.dumps(dict(leader=leader, candidate=candidate)).encode(),
    {"Authorization": "Basic " + auth, "Content-Type": "application/json"})
with urllib.request.urlopen(request, timeout=60) as response:
    print(response.status)
"""
    subprocess.run(["docker", "exec", "-i", local("bdz_postgres-1"), "/opt/patroni/bin/python", "-",
                    roles["leader"], roles["sync_standby"]], input=program, text=True, check=True, timeout=75)
    if wait_ready("bdz", roles["leader"])["leader"] == roles["leader"]:
        raise RuntimeError("Planned Patroni switchover did not complete")


def main(stack, filename, step=None, mode="apply"):
    spec = yaml.safe_load(Path(filename).read_text())
    services = spec["services"]
    if step is None:
        existing = set(docker("service", "ls", "--filter", "label=com.docker.stack.namespace=" + stack,
                              "--format", "{{.Name}}").split())
        if not existing or (stack == "bdzrepo" and "bdzrepo_praefect" not in existing):
            print("bootstrap")
            return
        names = list(services)
        if stack == "bdz":
            roles = wait_ready(stack, "postgres-1")
            order = [roles["replica"], roles["sync_standby"], roles["leader"]]
            names = order + [n for n in names if n not in order]
        print(*names, sep="\n")
        return
    if step == "bootstrap":
        if mode == "recreate":
            raise RuntimeError("Rehearsal requires a fully deployed stack")
        deploy(stack, spec)
        return
    if step not in services or mode not in ("apply", "recreate"):
        raise ValueError(f"Unknown service or rollout mode: {step}, {mode}")
    service = f"{stack}_{step}"
    info = wait_ready(stack, step)
    if info and step == info["leader"]:
        image = docker("service", "inspect", "-f", "{{.Spec.TaskTemplate.ContainerSpec.Image}}", service)
        if mode == "recreate" or image != services[step]["image"]:
            switchover(info)
    previous_tasks = set()
    if mode == "recreate":
        # The Docker CLI rebuilds ContainerSpec and sorts mounts on --force. Keep the
        # exact spec so the subsequent declarative deployment is a no-op.
        record, = json.loads(docker("service", "inspect", service))
        current = record["Spec"]
        if current["Name"] != service or current["UpdateConfig"]["Parallelism"] != 1 or current["UpdateConfig"]["Delay"] != 5_000_000_000:
            raise RuntimeError(f"{service}: unexpected rolling policy")
        previous_tasks = set(docker("service", "ps", "-q", "--filter", "desired-state=running", service).split())
        if not previous_tasks:
            raise RuntimeError(f"{service}: no running tasks")
        task = current["TaskTemplate"]
        task["ForceUpdate"] = task.get("ForceUpdate", 0) + 1
        version = docker("version", "-f", "{{.Server.APIVersion}}")
        url = f"http://localhost/v{version}/services/{record['ID']}/update?version={record['Version']['Index']}&registryAuthFrom=spec"
        subprocess.run(["curl", "--unix-socket", "/var/run/docker.sock", "-fsS", "--max-time", "15",
                        "-H", "Content-Type: application/json", "--data-binary", "@-", url],
                       input=json.dumps(current), text=True, check=True, stdout=subprocess.DEVNULL)
    else:
        deploy(stack, {**spec, "services": {step: services[step]}})
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        state = docker("service", "inspect", "-f", "{{if .UpdateStatus}}{{.UpdateStatus.State}}{{end}}",
                       service)
        if state in ("", "completed"):
            if not previous_tasks:
                break
            running = set(docker("service", "ps", "-q", "--filter", "desired-state=running", service).split())
            if len(running) == len(previous_tasks) and running.isdisjoint(previous_tasks):
                break
        elif state != "updating":
            raise RuntimeError(f"{service}: update state {state}")
        time.sleep(2)
    else:
        raise RuntimeError(f"{service}: update still in progress")
    wait_ready(stack, step)


if __name__ == "__main__":
    main(*sys.argv[1:])
