"""Archive superseded Omnibus config files only after verifying the live mounts."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import stat
import subprocess

store = Path("/run/bdzprivate/config")
if subprocess.check_output(["findmnt", "-rn", "-o", "SOURCE", "-M", store], text=True).strip() != "/dev/mapper/bdzprivate-config":
    raise SystemExit("Private filesystem is not mounted")
number = subprocess.check_output(["hostname", "-s"], text=True).strip().split("-")[-1]
roles = [
    ("bdz_gitlab", "web", Path("/srv/bdz/gitlab-web"), ["gitlab-rails/etc", "gitlab-shell", "gitlab-workhorse"]),
    (f"bdzrepo_gitaly-{number}", "gitaly", Path("/srv/bdz/git-replicas/gitaly"), ["gitaly"]),
    ("bdzrepo_praefect", "praefect", Path("/srv/bdz/git-replicas/praefect"), ["praefect"]),
]
archive = store / "previous"
os.umask(0o077)
files = []
for service, role, base, generated in roles:
    cid, = subprocess.check_output(["docker", "ps", "-q", "--filter", "health=healthy", "--filter",
                                    "label=com.docker.swarm.service.name=" + service], text=True).split()
    mounts = json.loads(subprocess.check_output(["docker", "inspect", "-f", "{{json .Mounts}}", cid]))
    mounts = {m["Destination"]: m for m in mounts}
    if mounts["/etc/gitlab"]["Source"] != str(store / "omnibus" / role):
        raise SystemExit(f"{role}: expected encrypted /etc/gitlab")
    for path in ["/opt/gitlab/embedded/nodes", *("/var/opt/gitlab/" + sub for sub in generated)]:
        if mounts[path]["Type"] != "tmpfs":
            raise SystemExit(f"{role}: expected tmpfs at {path}")
    for directory in [base / "config", *(base / "data" / sub for sub in generated)]:
        # Gitaly's run/ contains live executables. Workhorse sockets are live, too.
        # Move only regular top-level configuration files from the superseded tree.
        if not directory.exists():
            continue
        if directory.is_symlink() or not directory.resolve().is_relative_to(base.resolve()):
            raise SystemExit(f"Unexpected config directory {directory}")
        for src in directory.iterdir():
            if stat.S_ISREG(src.lstat().st_mode):
                files.append((src, archive / role / src.relative_to(base)))

# These were used to register the original Docker Secrets; preserve them under encryption.
seed = Path("/srv/bdz/gitlab-ha-seed")
for name in ("gitlab_identity", "gitaly_auth", "redis_auth"):
    src = seed / name
    if src.is_file() and not src.is_symlink():
        files.append((src, archive / "original-seed" / name))

def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()

for src, dst in files:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        tmp = dst.with_name("." + dst.name + ".tmp")
        shutil.copy2(src, tmp)
        os.chown(tmp, src.stat().st_uid, src.stat().st_gid)
        tmp.replace(dst)
    if digest(src) != digest(dst):
        raise SystemExit(f"Archive differs for {src}")
if files:
    subprocess.run(["sync", "-f", store], check=True)
    for src, dst in files:
        if digest(src) != digest(dst):
            raise SystemExit(f"Source changed while archiving {src}")
        src.unlink()
print(f"{len(files)} config files archived on the encrypted filesystem")
