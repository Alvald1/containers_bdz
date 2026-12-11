#!/usr/bin/env bash
# Administrative CLI. The credential stays in the container's process environment.
set -euo pipefail
container=bdz-valkey-sentinel
if [[ $(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null || true) != true ]]; then
    container=bdz-valkey-server
fi
exec docker exec -i "$container" sh -ec '
    export REDISCLI_AUTH="$(cat /run/secrets/redis_auth)"
    cli=/opt/gitlab/embedded/bin/valkey-cli
    if [ "$1" = master ]; then
        shift
        endpoint=$("$cli" -e --raw -h 127.0.0.1 -p 26379 SENTINEL get-master-addr-by-name bdz-gitlab)
        host=$(echo "$endpoint" | head -1)
        port=$(echo "$endpoint" | tail -1)
        case "$host" in 10.61.10.11|10.61.20.11|10.61.30.11) ;; *) exit 1 ;; esac
        case "$port" in 6379|6380) ;; *) exit 1 ;; esac
        exec "$cli" -e --raw -h "$host" -p "$port" "$@"
    fi
    exec "$cli" -e --raw "$@"
' _ "$@"
