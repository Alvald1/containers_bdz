"""Install an initial config only; Valkey rewrites replica roles and Sentinel epochs."""
import os
from pathlib import Path
import re
import sys

service = sys.argv[1]
if service not in ("server", "sentinel"):
    raise SystemExit("Unknown service")
destination = Path("/run/bdzprivate/config") / service / "node.conf"
if destination.exists():
    sys.exit(0)
password = Path("/run/bdzprivate/auth").read_text().strip()
if not re.fullmatch(r"[a-fA-F0-9]{64}", password):
    raise SystemExit("Invalid credential format")
config = (Path("/etc/bdz-ha-valkey") / (service + ".seed")).read_text()
auth_line = "masterauth" if service == "server" else "sentinel auth-pass bdz-gitlab"
os.umask(0o077)
tmp = destination.with_suffix(".tmp")
tmp.write_text(f"{config}\nrequirepass {password}\n{auth_line} {password}\n")
os.chown(tmp, 997, 997)
os.replace(tmp, destination)
