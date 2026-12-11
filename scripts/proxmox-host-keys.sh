#!/usr/bin/env bash
# Read the public guest keys through the already trusted Proxmox hosts.
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
config="$HOME/Documents/ChatGPT/bdz_basynya/ansible/vault/workload-ssh.conf"
cache="$root/ansible/.cache"
mkdir -p "$cache"
candidate=$(mktemp "$cache/guest-keys.XXXXXX")
trap 'rm -f -- "$candidate"' EXIT
for node in 1 2 3; do
  disk="/dev/zvol/rpool/data/vm-$((170 + node))-disk-0-part1"
  key=$(ssh -F "$config" "serv$node" \
    "sudo -n debugfs -c -R 'cat /etc/ssh/ssh_host_ed25519_key.pub' '$disk' 2>/dev/null" \
    | awk '$1 == "ssh-ed25519" && length($2) > 40 {print $1, $2}')
  test -n "$key"
  printf '%s %s\n' "10.61.$((node * 10)).11" "$key" >> "$candidate"
done
keys="$cache/proxmox-known-hosts"
if [[ -s "$keys" ]] && ! cmp -s "$keys" "$candidate"; then
  echo "Ключи гостей изменились. Сверьте VMID и отпечатки перед обновлением $keys." >&2
  exit 1
fi
mv -- "$candidate" "$keys"
