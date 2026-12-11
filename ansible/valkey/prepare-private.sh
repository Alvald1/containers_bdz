#!/usr/bin/env bash
# Initialize only a new regular file. The AOF and guest disk are never formatted.
set -euo pipefail
umask 077
private=/var/lib/bdz-private
credential=/etc/credstore.encrypted/bdz-valkey-auth
volume_key=/etc/credstore.encrypted/bdz-config-key
install -d -m 0700 "$private" /etc/credstore.encrypted
exec 9>"$private/.lock"
flock -x 9
work=$(mktemp -d /run/bdz-valkey-init.XXXXXXXX)
image=$(mktemp "$private/.new.XXXXXXXX")
mapper="bdzprivate-init-${work##*.}"
opened=false
cleanup() {
    if [[ $opened == true ]]; then cryptsetup close "$mapper"; fi
    rm -f -- "$image" "$work/auth" "$work/key"
    rmdir "$work"
}
trap cleanup EXIT
web=$(docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab)
[[ -n "$web" && "$web" != *$'\n'* ]]
docker exec "$web" cat /run/secrets/redis_auth > "$work/auth"
grep -Eq '^[[:xdigit:]]{64}$' "$work/auth"
if [[ ! -e "$credential" ]]; then
    systemd-creds encrypt --with-key=host --name=redis_auth "$work/auth" "$credential"
fi
systemd-creds decrypt --name=redis_auth "$credential" - | cmp -s - "$work/auth"
if [[ ! -s "$volume_key" ]]; then
    test ! -e "$private/config.luks"
    openssl rand 48 | systemd-creds encrypt --with-key=host --name=volume_key - "$volume_key"
fi
systemd-creds decrypt --name=volume_key "$volume_key" "$work/key"
if [[ -f "$private/config.luks" ]]; then
    cryptsetup open --test-passphrase --key-file "$work/key" "$private/config.luks"
    exit 0
fi
truncate -s 64M "$image"
cryptsetup luksFormat --batch-mode --type luks2 --pbkdf pbkdf2 --key-file "$work/key" "$image"
cryptsetup open --key-file "$work/key" "$image" "$mapper"
opened=true
uuid=$(cryptsetup luksUUID "$image")
[[ $(dmsetup info -c --noheadings -o uuid "$mapper" | xargs) == "CRYPT-LUKS2-${uuid//-/}-$mapper" ]]
mkfs.ext4 -q -m 0 -L bdzprivatecfg "/dev/mapper/$mapper"
cryptsetup close "$mapper"
opened=false
mv -T "$image" "$private/config.luks"
echo initialized
