#!/usr/bin/python3
"""Publish local Swarm task counters for the node exporter textfile collector."""
import json
from pathlib import Path
import subprocess

root = Path("/var/lib/bdz-metrics")
ids = subprocess.check_output(["docker", "ps", "-q"], text=True).split()
fmt = ('{{with or (index .Config.Labels "com.docker.swarm.service.name") '
       '(index .Config.Labels "bdz.monitoring.service")}}{{$.State.Pid}} {{$.ID}} {{.}}{{end}}')
rows = subprocess.check_output(["docker", "inspect", "--format", fmt, *ids], text=True).splitlines() if ids else []
samples = []
for row in filter(str.strip, rows):
    pid, task, service = row.split()
    proc = Path("/proc") / pid
    try:
        cgroup = next(v[3:] for v in (proc / "cgroup").read_text().splitlines() if v.startswith("0::"))
        cg = Path("/sys/fs/cgroup") / cgroup.lstrip("/")
        cpu = dict(line.split() for line in (cg / "cpu.stat").read_text().splitlines())
        values = {"cpu_seconds_total": int(cpu["usage_usec"]) / 1e6,
                  "memory_bytes": int((cg / "memory.current").read_text()),
                  "network_receive_bytes_total": 0, "network_transmit_bytes_total": 0}
        for line in (proc / "net/dev").read_text().splitlines()[2:]:
            name, counters = line.split(":")
            if name.strip() != "lo":
                fields = counters.split()
                values["network_receive_bytes_total"] += int(fields[0])
                values["network_transmit_bytes_total"] += int(fields[8])
    except (FileNotFoundError, ProcessLookupError, StopIteration):
        continue
    for metric, value in values.items():
        samples.append(f'bdz_task_{metric}{{service={json.dumps(service)},task="{task[:12]}"}} {value}\n')

tmp = root / "swarm.prom.tmp"
tmp.write_text("".join(samples))
tmp.replace(root / "swarm.prom")
