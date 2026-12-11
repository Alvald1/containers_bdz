#!/usr/bin/env bash
set -euo pipefail
# omnibus-ctl removes the nodes directory before each Chef run. Keep the tmpfs
# mount itself, and remove every previous entry including hidden files.
cache=/opt/gitlab/embedded/nodes
[[ $(findmnt -rn -o FSTYPE -M "$cache") == tmpfs ]]
files=(/opt/gitlab/embedded/lib/ruby/gems/*/gems/omnibus-ctl-*/lib/omnibus-ctl.rb)
[[ ${#files[@]} == 1 && -f "${files[0]}" ]]
old='      status = run_command("rm -rf #{node_cache_path}")'
new='      status = run_command("find #{node_cache_path} -mindepth 1 -delete")'
if grep -Fxq "$old" "${files[0]}"; then
    [[ $(grep -Fxc "$old" "${files[0]}") == 1 ]]
    sed -i 's|run_command("rm -rf #{node_cache_path}")|run_command("find #{node_cache_path} -mindepth 1 -delete")|' "${files[0]}"
fi
grep -Fxq "$new" "${files[0]}"
if [[ -f /run/secrets/gitlab_identity ]]; then
    tar -xf /run/secrets/gitlab_identity -C /etc/gitlab
fi
exec /assets/init-container
