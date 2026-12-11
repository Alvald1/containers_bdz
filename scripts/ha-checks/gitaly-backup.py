"""Take and validate a repo-only GitLab archive on a guest; print only SHA receipts."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib, os, re, subprocess, sys, tarfile, tempfile

expected = sys.argv[1]
if not re.fullmatch('[a-f0-9]{40}', expected):
    raise SystemExit('A full acceptance commit SHA is required')
os.umask(0o077)
def run(*argv, **opts):
    return subprocess.check_output(argv, **opts)
cid, = run('docker','ps','-q','--filter','label=com.docker.swarm.service.name=bdz_gitlab',text=True).split()
tag = datetime.now(timezone.utc).strftime('pre-praefect-%Y%m%dT%H%M%SZ')
backup_dir = Path('/srv/bdz/gitlab-web/data/backups')
with (backup_dir/(tag+'.log')).open('wb') as log:
    subprocess.run(['docker','exec',cid,'gitlab-backup','create','BACKUP='+tag,
        'SKIP=db,uploads,builds,artifacts,lfs,terraform_state,registry,pages,packages,ci_secure_files,external_diffs'],
        stdout=log,stderr=subprocess.STDOUT,check=True)
archive=backup_dir/(tag+'_gitlab_backup.tar')
archive.chmod(0o600)
with tempfile.TemporaryDirectory(dir=backup_dir) as tmp, tarfile.open(archive) as tar:
    # The current installation has one project with Git objects. Keep every other
    # backed-up repository in the original archive even when verifying only this one.
    matches = [m for m in tar if m.isfile() and m.name.endswith('.bundle') and '.wiki.git/' not in m.name]
    checked = False
    for i, member in enumerate(matches):
        bundle=Path(tmp)/f'{i}.bundle'
        with tar.extractfile(member) as source, bundle.open('wb') as dest:
            import shutil
            shutil.copyfileobj(source,dest)
        mirror=Path(tmp)/f'{i}.git'
        run('git','clone','--quiet','--mirror',str(bundle),str(mirror))
        run('git','-C',str(mirror),'fsck','--full')
        head=subprocess.run(['git','-C',str(mirror),'rev-parse','--verify','refs/heads/ha-proof'],capture_output=True,text=True)
        if head.returncode==0 and head.stdout.strip()==expected: checked=True
    if not checked: raise RuntimeError('The verified archive does not contain the expected branch head')
with archive.open('rb') as f: digest=hashlib.file_digest(f,'sha256').hexdigest()
print('Archive',archive,'SHA256',digest,'verified ha-proof',expected)
