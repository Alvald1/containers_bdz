#!/usr/bin/env bash
# Copy the saved administrator password to the local macOS clipboard.
set +x
set -euo pipefail
usage() { echo 'Usage: scripts/proxmox-copy-password.sh [grafana|gitlab|grafana-archive]' >&2; exit 2; }
(( $# <= 1 )) || usage
case "${1-grafana}" in
  grafana)
    for host in host-a host-b host-c; do
      if password=$(tsh ssh --proxy=teleport.gribovka.ru "alvald1@$host" 'sudo -n cat /opt/bdz/observability/admin-password') &&
        [[ -n "$password" && "$password" != *$'\n'* ]]; then
        printf '%s' "$password" | pbcopy
        exit 0
      fi
    done
    echo 'Could not read the HA Grafana password through Teleport.' >&2
    exit 1 ;;
  gitlab) selector='label=com.docker.swarm.service.name=bdz_gitlab'; secret=gitlab_root_password ;;
  grafana-archive) selector='name=^/bdz-monitoring-grafana-1$'; secret=grafana_admin ;;
  *) usage ;;
esac
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config="$(cd "$root/../bdz_basynya/ansible/vault" && pwd)/workload-ssh.conf"
keys="$root/ansible/.cache/proxmox-known-hosts"
for node in 1 2 3; do
  if password=$(ssh -F "$config" -o "UserKnownHostsFile=\"$keys\"" -o StrictHostKeyChecking=yes \
    -o BatchMode=yes -o ConnectTimeout=4 -J "$(printf 'leaf%02d' "$node")" "bdz@10.61.$((node*10)).11" \
    "set -eu; id=\$(sudo -n docker ps -q --filter '$selector'); test -n \"\$id\"; sudo -n docker exec \"\$id\" cat /run/secrets/$secret"); then
    if [[ -n "$password" ]]; then printf '%s' "$password" | pbcopy; exit 0; fi
  fi
done
echo 'No available guest provided the credential.' >&2
exit 1
