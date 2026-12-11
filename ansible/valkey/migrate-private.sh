#!/usr/bin/env bash
# Move one replica's mutable configuration. Keep its AOF and its replication identity.
set -euo pipefail
umask 077
old=/srv/bdz/valkey
private=/run/bdzprivate/config
unit=/etc/systemd/system/bdz-valkey@.service
staged=/etc/bdz-ha-valkey/valkey-private.service
marker=/etc/bdz-ha-valkey/private-config
cli=/usr/local/sbin/bdz-valkey
if [[ -f "$marker" ]]; then exit 0; fi
[[ $(findmnt -rn -o SOURCE -M "$private") == /dev/mapper/bdzprivate-config ]]
[[ $("$cli" -h 127.0.0.1 -p 6380 ROLE | head -1) == slave ]]
cmp -s /etc/bdz-ha-valkey/auth /run/bdzprivate/auth
install -m 0600 "$unit" /etc/bdz-ha-valkey/valkey-before-private.service
rollback() {
    systemctl stop bdz-valkey@sentinel bdz-valkey@server
    for kind in server sentinel; do
        if [[ -s "$private/$kind/node.conf" ]]; then
            install -o 997 -g 997 -m 0600 "$private/$kind/node.conf" "$old/$kind/node.conf"
        fi
    done
    install -m 0644 /etc/bdz-ha-valkey/valkey-before-private.service "$unit"
    systemctl daemon-reload
    systemctl start bdz-valkey@server bdz-valkey@sentinel
}
trap rollback ERR
systemctl stop bdz-valkey@sentinel bdz-valkey@server
for kind in server sentinel; do
    install -o 997 -g 997 -m 0600 "$old/$kind/node.conf" "$private/$kind/node.conf"
    cmp -s "$old/$kind/node.conf" "$private/$kind/node.conf"
done
install -m 0644 "$staged" "$unit"
systemctl daemon-reload
systemctl start bdz-valkey@server bdz-valkey@sentinel
for _ in {1..60}; do
    if "$cli" -h 127.0.0.1 -p 6380 INFO replication | tr -d '\r' | grep -qx 'master_link_status:up' &&
       "$cli" -h 127.0.0.1 -p 26379 PING | grep -qx PONG; then break; fi
    sleep 2
done
"$cli" -h 127.0.0.1 -p 6380 INFO replication | tr -d '\r' | grep -qx 'master_link_status:up'
"$cli" -h 127.0.0.1 -p 26379 PING | grep -qx PONG
for kind in server sentinel; do
    docker inspect --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}' "bdz-valkey-$kind" |
      grep -Fx "$private/$kind /config"
done
touch "$marker"
trap - ERR
echo migrated
