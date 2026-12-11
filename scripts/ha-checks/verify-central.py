"""Check receiver data independently through each HA endpoint."""
import json
import ssl
import sys
import time
from urllib.parse import urlencode
from urllib.request import urlopen

context = ssl.create_default_context(cafile="/etc/bdz/pki/observability/ca.crt")
context.load_cert_chain("/etc/bdz/pki/observability/tls.crt", "/etc/bdz/pki/observability/tls.key")
nodes = {f"containers-bdz-manager-{i}" for i in (1, 2, 3)}

def query(port, path, expr):
    url = f"https://{sys.argv[1]}:{port}/{path}?" + urlencode({"query": expr})
    with urlopen(url, context=context, timeout=15) as result:
        return json.load(result)["data"]["result"]

for metric in ("node_time_seconds", "bdz_task_cpu_seconds_total", "bdz_task_memory_bytes",
               "bdz_task_network_receive_bytes_total", "bdz_task_network_transmit_bytes_total"):
    rows = query(9090, "api/v1/query", f'max by(instance)(timestamp({metric}{{instance=~"containers-bdz-manager-[123]"}}))')
    fresh = {row["metric"]["instance"] for row in rows if float(row["value"][1]) > time.time() - 150}
    if fresh != nodes:
        sys.exit(f"{metric}: missing current samples from {sorted(nodes - fresh)}")
rows = query(3100, "loki/api/v1/query", 'sum by(node)(count_over_time({job="docker",node=~"containers-bdz-manager-[123]"}[5m]))')
seen = {row["metric"]["node"] for row in rows if float(row["value"][1]) > 0}
if seen != nodes:
    sys.exit(f"Loki: missing recent logs from {sorted(nodes - seen)}")
print("Five fresh metric families and recent Docker logs from all three Swarm managers")
