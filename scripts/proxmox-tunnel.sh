#!/usr/bin/env bash
# Keep the operator's loopback ports after the connected manager goes offline.
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config="$(cd "$root/../bdz_basynya/ansible/vault" && pwd)/workload-ssh.conf"
keys="$root/ansible/.cache/proxmox-known-hosts"
child=
stop() {
  if [[ -n "$child" ]]; then kill "$child" 2>/dev/null || true; fi
  exit 0
}
trap stop TERM INT HUP

# A port owned by another program is a local conflict; cycling VMs cannot fix it.
python3 - <<'PY'
import socket
sockets = []
for port in (18081, 2222, 3000):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", port))
    except OSError as exc:
        raise SystemExit(f"Local port {port} is unavailable: {exc}")
    sockets.append(sock)
PY

while true; do
  for node in 1 2 3; do
    ssh -F "$config" -o "UserKnownHostsFile=\"$keys\"" \
      -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
      -o ConnectTimeout=4 -o ServerAliveInterval=3 -o ServerAliveCountMax=2 \
      -J "$(printf 'leaf%02d' "$node")" -N \
      -L 127.0.0.1:18081:127.0.0.1:8080 \
      -L 127.0.0.1:2222:127.0.0.1:2222 \
      -L 127.0.0.1:3000:127.0.0.1:3000 \
      "bdz@10.61.$((node*10)).11" &
    child=$!
    wait "$child" || true
    child=
  done
  sleep 2
done
