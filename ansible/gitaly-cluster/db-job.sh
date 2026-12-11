#!/bin/bash
# This temporary job keeps PostgreSQL superuser credentials out of Praefect.
set -euo pipefail
script=/etc/bdz-gitaly-cluster/db-init.sh
config=bdzrepo_db_init_$(sha256sum "$script" | cut -c1-16)
job=bdzrepo-schema-bootstrap
if docker service inspect "$job" >/dev/null 2>&1; then
    echo "An existing database bootstrap job must finish before retrying." >&2; exit 1
fi
docker config inspect "$config" >/dev/null 2>&1 || docker config create "$config" "$script" >/dev/null
image=$(docker service inspect bdz_postgres-1 -f '{{.Spec.TaskTemplate.ContainerSpec.Image}}')
docker service create --detach --name "$job" --no-resolve-image --mode replicated-job --restart-condition none \
  --network bdz_backend --no-healthcheck --constraint "node.hostname==$(hostname -s)" \
  --secret source=bdz_postgres_password,target=pg_admin --secret source=bdzrepo_database,target=praefect_db_password \
  --config "source=$config,target=/bootstrap.sh,mode=0555" --entrypoint /bin/bash "$image" /bootstrap.sh >/dev/null
trap 'docker service rm "$job" >/dev/null' EXIT
for n in {1..90}; do
    task=$(docker service ps -q "$job" | head -1)
    if [[ -n "$task" ]]; then
        state=$(docker inspect -f '{{.Status.State}}' "$task")
        case "$state" in
            complete) echo 'Praefect DB owner authentication verified'; exit 0 ;;
            failed|rejected) echo "Praefect DB bootstrap task: $state" >&2; exit 1 ;;
        esac
    fi
    sleep 2
done
exit 1
