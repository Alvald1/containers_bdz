"""Install the Swarm dashboard in the shared Grafana database from its source JSON."""
import base64
import json
from pathlib import Path
import ssl
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

host = sys.argv[1]
board = json.loads(Path(sys.argv[2]).read_text())
context = ssl.create_default_context(cafile="/etc/bdz/pki/observability/ca.crt")
password = Path("/opt/bdz/observability/admin-password").read_bytes().strip()
auth = base64.b64encode(b"admin:" + password).decode()
uid = board["uid"]
node = 'instance=~"containers-bdz-manager-[123]"'
for panel in board["panels"]:
    for target in panel["targets"]:
        expr = target["expr"]
        if panel["datasource"]["uid"] == "loki":
            expr = expr.replace('{job="docker"}', '{job="docker",node=~"containers-bdz-manager-[123]"}')
        else:
            expr = expr.replace("node_memory_MemAvailable_bytes", "node_memory_MemAvailable_bytes{" + node + "}")
            expr = expr.replace("{mode=", "{" + node + ",mode=").replace('{device="eth0"}', "{" + node + ',device=~"eth0|ens18"}')
        target["expr"] = expr

def api(path, body=None):
    request = Request("https://" + host + ":3000/api/" + path,
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
    with urlopen(request, timeout=15, context=context) as response:
        return json.load(response)

try:
    current = api("dashboards/uid/" + uid)["dashboard"]
except HTTPError as error:
    if error.code != 404:
        raise
    current = {}
if current and current["title"] != board["title"]:
    sys.exit("Dashboard UID belongs to another dashboard")
if not current or any(current.get(k) != board[k] for k in ("title", "panels", "refresh", "time")):
    board["version"] = current.get("version", 0)
    api("dashboards/db", {"dashboard": board, "overwrite": False,
                          "message": "Configure the containers BDZ dashboard"})
    print("updated")
result = api("dashboards/uid/" + uid)["dashboard"]
if result["panels"] != board["panels"]:
    sys.exit("Grafana panel readback differs from source")
print(uid, len(result["panels"]), "panels")
