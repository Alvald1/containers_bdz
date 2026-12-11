#!/usr/bin/env bash
# Run from the prepared controller. The Terraform plan may only create the three managers.
set +x
set -euo pipefail
umask 077
case "${1:-}" in
    '') existing=false ;;
    --existing) existing=true ;;
    *) echo "Usage: $0 [--existing]" >&2; exit 2 ;;
esac
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
fabric=$(cd -- "$root/../bdz_basynya/ansible" && pwd)
export PATH="$root/.tools:$PATH"
cd "$root/ansible"
play() { "$root/.venv/bin/ansible-playbook" -i proxmox-inventory.yml "$@"; }
fabric_play() {
    (cd "$fabric" && .venv/bin/ansible-playbook -i inventory.ini -e "@$work/fabric-vars.json" "$@")
}
guest() {
    local n=$1
    shift
    ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -F "$fabric/vault/workload-ssh.conf" \
        -o "UserKnownHostsFile=\"$root/ansible/.cache/proxmox-known-hosts\"" -J "leaf0$n" "bdz@10.61.${n}0.11" "$@"
}
tf() { "${TERRAFORM:-terraform}" -chdir="$root/terraform-proxmox" "$@"; }

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
python3 -c 'import json,sys; print(json.dumps({"container_security_known_hosts":sys.argv[1]}))' \
    "$root/ansible/.cache/proxmox-known-hosts" > "$work/fabric-vars.json"
# Proxmox VMs still use Cloud.ru for remote state and the pinned PostgreSQL image.
if [[ -z ${AWS_ACCESS_KEY_ID:-} && -z ${AWS_SECRET_ACCESS_KEY:-} && -z ${AWS_PROFILE:-} ]]; then
    source "$root/scripts/cloudru-auth.sh"
    export AWS_ACCESS_KEY_ID="ef1bdf96-f160-40b3-844a-7df532ca99b9:${AUTH_KEY_ID}"
    export AWS_SECRET_ACCESS_KEY="$AUTH_SECRET"
fi
if [[ -z ${PROXMOX_VE_API_TOKEN:-} && -z ${PROXMOX_VE_PASSWORD:-} ]]; then
    PROXMOX_VE_PASSWORD=$(cd "$fabric" && .venv/bin/python -c '
import subprocess, yaml
record = subprocess.check_output([".venv/bin/ansible-vault", "view", "vault/users.yml"])
print(yaml.safe_load(record)["vault_adminvm_password"])
')
    export PROXMOX_VE_PASSWORD PROXMOX_VE_USERNAME=adminvm@pam
fi
if [[ ! -s "$root/terraform-proxmox/.terraform/terraform.tfstate" ]] || ! tf validate >/dev/null 2>&1; then
    tf init -input=false -lockfile=readonly
fi
tf plan -input=false -out="$work/plan"
tf show -json "$work/plan" | python3 -c '
import json, sys
changes = [r for r in json.load(sys.stdin)["resource_changes"] if r["change"]["actions"] != ["no-op"]]
allowed = {f"proxmox_virtual_environment_vm.manager[\"manager-{n}\"]" for n in (1, 2, 3)}
if (changes and sys.argv[1] == "true") or any(r["address"] not in allowed or r["change"]["actions"] != ["create"] for r in changes):
    sys.exit("Unexpected Terraform change. Review the plan before modifying existing VMs.")
' "$existing"
if [[ $existing == true ]]; then
    # Update service specs only. Fabric, RBAC, database schemas and disk bootstrap
    # belong to initial provisioning and have separate maintenance procedures.
    python3 "$root/scripts/cache-proxmox-images.py"
    play proxmox-site.yml --tags images
    play proxmox-update.yml
    fabric_play "$root/ansible/proxmox-central-verify.yml"
    exit 0
fi
tf apply -input=false "$work/plan"
for attempt in {1..30}; do
    if bash "$root/scripts/proxmox-host-keys.sh"; then break; fi
    if [[ $attempt == 30 ]]; then exit 1; fi
    sleep 5
done
python3 "$root/scripts/cache-proxmox-images.py"
fabric_play "$root/ansible/proxmox-monitoring-pki.yml"
# A fresh deployment must never enter a data migration on an existing legacy installation.
for n in 1 2 3; do
    guest "$n" 'sudo -n sh -s' > "$work/state-$n" <<'STATE'
if test -f /etc/bdz-ha-app/migrated; then echo established
elif test -f /etc/bdz-fresh-install; then echo initializing
elif ! test -e /srv/bdz/gitlab && ! test -e /etc/drbd.d/bdz-ha.res && ! test -e /var/lib/docker/swarm/state.json; then echo empty
else echo unknown; fi
STATE
done
if ! grep -qx established "$work/state-1" || ! grep -qx established "$work/state-2" || ! grep -qx established "$work/state-3"; then
    for n in 1 2 3; do grep -Eq '^(empty|initializing)$' "$work/state-$n" || { echo "Mixed or existing installation: inspect before bootstrap." >&2; exit 1; }; done
    for n in 1 2 3; do guest "$n" 'sudo -n touch /etc/bdz-fresh-install'; done
    play proxmox-site.yml --skip-tags observability,valkey
    signature=$(guest 1 'sudo -n lsblk -dnro FSTYPE /dev/disk/by-id/scsi-SQEMU_QEMU_HARDDISK_BDZHA171')
    if [[ -z "$signature" ]]; then
        play ha-storage-bootstrap.yml -e storage_confirm_new_serials=BDZHA171,BDZHA172,BDZHA173
    fi
    play ha-storage.yml -e '{"storage_initial_owner":true}'
    guest 1 'mountpoint -q /srv/bdz-ha'
    # Keep a verified off-node recovery copy before the initial HA transition.
    guest 1 'sudo -n bash -s' < "$root/scripts/ha-app-backup.sh" > "$work/backup.log"
    read -r backup < "$work/backup.log"
    [[ $backup =~ ^/srv/bdz/gitlab-pre-ha-[A-Za-z0-9]+$ ]]
    guest 1 "sudo -n tar -C '$backup' -cf - SHA256SUMS gitlab-backup.tar etc-gitlab.tar redis.rdb" | \
        guest 3 "sudo -n sh -ec 'umask 077; mkdir -p $backup; cd $backup; tar -xf -; sha256sum -c SHA256SUMS'"
    play ha-app-migrate.yml -e "gitlab_verified_backup=$backup"
fi
# Complete interrupted post-migration steps according to persisted cluster state.
owner=
for n in 1 2 3; do
    mounted=$(guest "$n" 'if mountpoint -q /srv/bdz-ha; then echo yes; else echo no; fi')
    if [[ $mounted == yes ]]; then
        [[ -z "$owner" ]] || { echo "Two storage owners" >&2; exit 1; }
        owner=$n
    fi
done
[[ -n "$owner" ]]
seed="10.61.${owner}0.11"
retired=$(guest "$owner" 'sudo -n sh -c "if test -f /etc/bdz-ha-valkey/legacy-retired; then echo yes; else echo no; fi"')
if [[ $retired == no ]]; then
    play proxmox-valkey.yml -e "valkey_seed_host=$seed valkey_seed_port=6379"
    play valkey-clients.yml
    port=$(guest "$owner" 'sudo -n bdz-valkey -p 26379 SENTINEL get-master-addr-by-name bdz-gitlab | tail -1')
    if [[ $port == 6379 ]]; then play valkey-promote.yml -e "valkey_legacy_host=$seed"; fi
    play valkey-retire.yml
fi
play proxmox-private-configs.yml
repo=$(guest 1 'sudo -n sh -c "if test -f /etc/bdz-gitaly-cluster/clients-enabled; then echo yes; else echo no; fi"')
if [[ $repo == no ]]; then
    play proxmox-gitaly-stage.yml proxmox-praefect-db.yml
    python3 "$root/scripts/praefect-pg-rollout.py"
    play proxmox-praefect-bootstrap.yml
fi
play proxmox-gitaly-stage.yml -e '{"praefect_db_ready":true}'
play proxmox-gitaly-clients.yml
play proxmox-site.yml proxmox-private-backend.yml ha-edge.yml
fabric_play "$root/ansible/proxmox-central-dashboard.yml"
fabric_play "$root/ansible/ha-edge-fabric.yml"
fabric_play playbooks/teleport/container-apps.yml
play ha-storage-verify.yml valkey-verify.yml verify.yml proxmox-config-verify.yml proxmox-private-verify.yml
fabric_play "$root/ansible/proxmox-central-verify.yml"
for n in 1 2 3; do
    guest "$n" 'sudo -n rm -f /etc/bdz-fresh-install'
done
