#!/usr/bin/env bash
# Independent checks on each Proxmox guest. No credentials enter the report.
set -euo pipefail
web=$(docker ps -q --filter health=healthy --filter label=com.docker.swarm.service.name=bdz_gitlab)
nginx=$(docker ps -q --filter label=com.docker.swarm.service.name=bdz_nginx)
[[ -n "$web" && -n "$nginx" && "$web" != *$'\n'* && "$nginx" != *$'\n'* ]]
public_host=gitlab.teleport.gribovka.ru
docker exec "$web" bash -ec '
   set -o pipefail
   for f in gitlab-secrets.json ssh_host_ed25519_key ssh_host_rsa_key ssh_host_ecdsa_key; do
      tar xOf /run/secrets/gitlab_identity "$f" | cmp --silent - "/etc/gitlab/$f"
   done'
echo "Original GitLab secrets and three SSH host keys match"
for service in puma sidekiq gitlab-workhorse; do docker exec "$web" gitlab-ctl status "$service"; done
docker exec "$nginx" grep -q 'server tasks.gitlab:80 resolve' /etc/nginx/conf.d/default.conf
docker inspect -f '{{json .Config.Healthcheck.Test}}' "$web" | grep -q '/-/readiness?all=1'
docker exec "$nginx" sh -ec '
   peers=$(nslookup tasks.gitlab 127.0.0.11 | awk '\''/^Name:/ {tasks=1;next} tasks && /^Address:/ {print $2}'\'' | sort -u)
   [ "$(echo "$peers" | wc -l)" = 3 ]
   for ip in $peers; do
       wget -q -O /dev/null -T 10 --header "Host: $1" "http://$ip/-/readiness?all=1"
       echo "nginx to web $ip OK"
   done' _ "$public_host"
for i in {1..15}; do
    local_ready=$(docker exec "$web" curl -sS -o /dev/null --max-time 10 -H "Host: $public_host" -w '%{http_code}' 'http://127.0.0.1/-/readiness?all=1')
    local_login=$(docker exec "$web" curl -sS -o /dev/null --max-time 10 -H "Host: $public_host" -w '%{http_code}' 'http://127.0.0.1/users/sign_in')
    through_nginx=$(curl -sS -o /dev/null --max-time 12 -H "Host: $public_host" -w '%{http_code}' 'http://127.0.0.1:8080/users/sign_in')
    echo "$(date -u +%FT%TZ) local_ready=$local_ready local_login=$local_login ingress_login=$through_nginx"
    [[ $local_ready == 200 && $local_login == 200 && $through_nginx == 200 ]]
    if [[ $i != 15 ]]; then sleep 3; fi
done
