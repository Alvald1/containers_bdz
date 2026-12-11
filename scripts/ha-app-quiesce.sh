#!/usr/bin/env bash
# Run only in the agreed write outage on the original Proxmox GitLab node.
set -euo pipefail
mountpoint -q /srv/bdz-ha
[[ $(findmnt --noheadings --output SOURCE --target /srv/bdz-ha) == /dev/drbd* ]]
test -s /srv/bdz/gitlab-ha-seed/gitlab_identity
test ! -e /srv/bdz-ha/gitlab/.ready
docker secret inspect bdz_gitlab_identity >/dev/null
cid=$(docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab)
if [[ -z "$cid" && -f /srv/bdz/gitlab-ha-seed/quiesced && $(docker service inspect -f '{{.Spec.Mode.Replicated.Replicas}}' bdz_gitlab) == 0 ]]; then
    exit 0
fi
test -n "$cid"
install -m 0600 /opt/containers-bdz/stack.yml /srv/bdz/gitlab-ha-seed/pre-ha-stack.yml
# Block new HTTP/SSH requests, finish active background work, then take the
# final RDB after the last application writer has stopped.
for service in nginx sshd gitlab-workhorse puma sidekiq; do
    docker exec "$cid" gitlab-ctl stop "$service"
done
test "$(docker exec "$cid" gitlab-redis-cli save | tr -d '\r')" = OK
docker service scale --detach=false bdz_gitlab=0
for _ in {1..120}; do
    if [[ -z $(docker ps -q --filter label=com.docker.swarm.service.name=bdz_gitlab) ]]; then
        touch /srv/bdz/gitlab-ha-seed/quiesced
        exit 0
    fi
    sleep 1
done
exit 1
