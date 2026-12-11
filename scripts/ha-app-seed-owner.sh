#!/usr/bin/env bash
# Run on manager-1, with the old GitLab stopped and the DRBD filesystem mounted here.
set -euo pipefail
umask 077
trap 'echo "GitLab data transfer failed at script line $LINENO" >&2' ERR
source=/srv/bdz/gitlab/data
seed=/srv/bdz/gitlab-ha-seed
root=/srv/bdz-ha/gitlab
image=gitlab/gitlab-ce:19.4.2-ce.0
mountpoint -q /srv/bdz-ha
[[ $(findmnt --noheadings --output SOURCE --target /srv/bdz-ha) == /dev/drbd* ]]
test -z "$(docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab)"
test -z "$(docker service ps --filter desired-state=running -q bdz_gitlab)"
test -s "$seed/gitlab_identity"
test -s "$source/redis/dump.rdb"
test ! -e "$root/.ready"
install -d -m 0700 "$root" "$root"/{auth,backend-config,backend-data,nfs-state}
install -d -m 0755 "$root/files"
tar -xf "$seed/gitlab_identity" -C "$root/backend-config"
for name in gitaly_auth redis_auth; do install -m 0400 "$seed/$name" "$root/auth/$name"; done
# Gitaly keeps repositories at their original path on a local POSIX filesystem.
cp -aT "$source/git-data" "$root/backend-data/git-data"
if [[ -d "$source/gitaly" ]]; then
    install -d "$root/backend-data/gitaly"
    if [[ -d "$source/gitaly/custom_hooks" ]]; then cp -aT "$source/gitaly/custom_hooks" "$root/backend-data/gitaly/custom_hooks"; fi
fi
cp -aT "$source/gitlab-rails/shared" "$root/files/shared"
cp -aT "$source/gitlab-rails/uploads" "$root/files/uploads"
cp -aT "$source/gitlab-ci/builds" "$root/files/builds"
for pair in 'git-data backend-data/git-data' 'gitlab-rails/shared files/shared' 'gitlab-rails/uploads files/uploads' 'gitlab-ci/builds files/builds'; do
    read -r old new <<< "$pair"
    diff --recursive --brief --no-dereference "$source/$old" "$root/$new"
done
# Redis starts from AOF in normal operation. Load the final legacy RDB once,
# then let Redis itself create and verify its multipart AOF before switching.
redis_dir="$root/backend-data/redis"
install -d -m 0750 -o 997 -g 997 "$redis_dir"
install -o 997 -g 997 -m 0600 "$source/redis/dump.rdb" "$redis_dir/dump.rdb"
bootstrap=bdz-gitlab-redis-conversion
docker run -d --rm --name "$bootstrap" --network none --user 997:997 \
    --volume "$redis_dir:/data" --entrypoint /opt/gitlab/embedded/bin/redis-server "$image" \
    --dir /data --port 0 --unixsocket /tmp/redis.sock --unixsocketperm 700 --appendonly no >/dev/null
trap 'docker stop --time 15 "$bootstrap" >/dev/null 2>&1 || true' EXIT
cli=(docker exec "$bootstrap" /opt/gitlab/embedded/bin/redis-cli -s /tmp/redis.sock)
for _ in {1..30}; do if [[ $("${cli[@]}" ping 2>/dev/null || true) == PONG ]]; then break; fi; sleep 1; done
[[ $("${cli[@]}" ping) == PONG ]]
before=$("${cli[@]}" dbsize)
[[ $before =~ ^[0-9]+$ ]]
[[ $("${cli[@]}" config set appendonly yes) == OK ]]
for _ in {1..120}; do
    status=$("${cli[@]}" info persistence | tr -d '\r')
    if grep -qx aof_enabled:1 <<< "$status" && grep -qx aof_rewrite_in_progress:0 <<< "$status" && grep -qx aof_last_bgrewrite_status:ok <<< "$status" && [[ -s "$redis_dir/appendonlydir/appendonly.aof.manifest" ]]; then break; fi
    sleep 1
done
[[ -s "$redis_dir/appendonlydir/appendonly.aof.manifest" ]]
[[ $("${cli[@]}" dbsize) == "$before" ]]
docker stop --time 15 "$bootstrap" >/dev/null
trap - EXIT
docker run --rm --network none --user 997:997 --volume "$redis_dir:/data:ro" --tmpfs /scratch:rw,mode=1777,size=256m --entrypoint /bin/bash "$image" -ec '
    cp -a /data/appendonlydir /scratch/aof
    /opt/gitlab/embedded/bin/redis-check-aof /scratch/aof/appendonly.aof.manifest'
sync -f "$root"
touch "$root/.ready"
sync -f "$root"
echo "Seeded repository and shared directories, verified AOF from $before Redis keys"
