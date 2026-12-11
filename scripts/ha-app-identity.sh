#!/usr/bin/env bash
# Run as root on the original Proxmox GitLab node before cutover.
set -euo pipefail
umask 077
source_config=/srv/bdz/gitlab/config
seed=/srv/bdz/gitlab-ha-seed
test -s "$source_config/gitlab-secrets.json"
test -s "$source_config/ssh_host_ed25519_key"
install -d -m 0700 "$seed"
if [[ ! -s "$seed/gitlab_identity" ]]; then
    (cd "$source_config" && tar cf "$seed/gitlab_identity.tmp" gitlab-secrets.json ssh_host_*_key ssh_host_*_key.pub trusted-certs)
    mv "$seed/gitlab_identity.tmp" "$seed/gitlab_identity"
fi
for name in gitaly_auth redis_auth; do
    if [[ ! -s "$seed/$name" ]]; then
        openssl rand -hex 32 > "$seed/$name.tmp"
        mv "$seed/$name.tmp" "$seed/$name"
    fi
done
for name in gitlab_identity gitaly_auth redis_auth; do
    digest=$(sha256sum "$seed/$name" | cut -d' ' -f1)
    if docker secret inspect "bdz_$name" >/dev/null 2>&1; then
        [[ $(docker secret inspect -f '{{index .Spec.Labels "bdz.digest"}}' "bdz_$name") == "$digest" ]]
    else
        docker secret create --label "bdz.digest=$digest" "bdz_$name" "$seed/$name" >/dev/null
    fi
done
echo 'GitLab identity and two backend authentication secrets registered'
