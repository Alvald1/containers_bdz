#!/usr/bin/env bash
# Run as root on the original Proxmox application guest. Standard GitLab
# backups omit configuration, SSH host keys and Redis, so retain them separately.
set -euo pipefail
umask 077
backup=$(mktemp -d /srv/bdz/gitlab-pre-ha-XXXXXXXX)
echo "$backup"
cid=$(docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab)
test -n "$cid"
tar --acls --xattrs --numeric-owner -cpf "$backup/etc-gitlab.tar" -C /srv/bdz/gitlab config
tar tf "$backup/etc-gitlab.tar" > "$backup/config-contents"
grep -qx 'config/gitlab-secrets.json' "$backup/config-contents"
grep -qx 'config/ssh_host_ed25519_key' "$backup/config-contents"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
docker exec "$cid" gitlab-backup create BACKUP="pre-ha-$stamp" >"$backup/gitlab-backup.log" 2>&1
mv "/srv/bdz/gitlab/data/backups/pre-ha-${stamp}_gitlab_backup.tar" "$backup/gitlab-backup.tar"
tar tf "$backup/gitlab-backup.tar" > "$backup/contents"
tar xOf "$backup/gitlab-backup.tar" db/database.sql.gz | gzip -t
rdb=/tmp/pre-ha-redis-$stamp.rdb
docker exec "$cid" /opt/gitlab/embedded/bin/redis-cli -s /var/opt/gitlab/redis/redis.socket --rdb "$rdb" >"$backup/redis-backup.log" 2>&1
docker exec "$cid" /opt/gitlab/embedded/bin/redis-check-rdb "$rdb" >>"$backup/redis-backup.log" 2>&1
docker cp "$cid:$rdb" "$backup/redis.rdb"
docker exec "$cid" rm "$rdb"
cd "$backup"
chown root:root gitlab-backup.tar etc-gitlab.tar redis.rdb
chmod 600 gitlab-backup.tar etc-gitlab.tar redis.rdb
sha256sum gitlab-backup.tar etc-gitlab.tar redis.rdb > SHA256SUMS
sha256sum -c SHA256SUMS
wc -c gitlab-backup.tar etc-gitlab.tar redis.rdb
