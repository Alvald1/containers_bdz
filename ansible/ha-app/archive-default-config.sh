#!/usr/bin/env bash
# Preserve the former default Gitaly settings on DRBD, encrypted on all replicas.
set -euo pipefail
umask 077
mountpoint -q /srv/bdz-ha
cd /srv/bdz-ha/gitlab
key=/run/bdzprivate/config/legacy-auth/gitaly_auth
test -s "$key"
docker inspect --format '{{range .Mounts}}{{println .Source .Destination}}{{end}}' bdz-gitlab-backend |
    grep -Fx '/run/bdzprivate/config/legacy-auth /run/secrets' >/dev/null
scratch=$(mktemp -d /run/bdz-legacy-archive.XXXXXXXX)
trap 'rm -rf -- "$scratch"' EXIT
export GNUPGHOME="$scratch/gnupg"
mkdir -m 0700 "$GNUPGHOME"
find auth backend-config backend-data/gitaly -maxdepth 1 -type f ! -name '*.pid' -print0 | sort -z > "$scratch/paths"
[[ -s "$scratch/paths" ]] || exit 0
tar --null --files-from="$scratch/paths" -cf "$scratch/previous.tar"
digest=$(sha256sum "$scratch/previous.tar" | cut -d' ' -f1)
mkdir -p private-archives
archive="private-archives/default-gitaly-$digest.tar.gpg"
if [[ ! -s "$archive" ]]; then
    gpg --batch --yes --pinentry-mode loopback --passphrase-file "$key" --cipher-algo AES256 \
        --output "$archive.new" --symmetric "$scratch/previous.tar"
    mv -T "$archive.new" "$archive"
fi
gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$key" --decrypt "$archive" | cmp -s - "$scratch/previous.tar"
tar --compare -f "$scratch/previous.tar"
sync -f "$archive"
while IFS= read -r -d '' file; do rm -- "$file"; done < "$scratch/paths"
echo archived
