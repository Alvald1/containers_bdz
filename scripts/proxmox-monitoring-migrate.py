#!/usr/bin/env python3
"""Quiesce original Swarm stores and stage a verified cold copy on the DRBD owner."""
import argparse
from pathlib import Path
import re
import shlex
import subprocess


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('backup_dir', help='directory from proxmox-monitoring-backup.yml')
args = parser.parse_args()
if not re.fullmatch(r'/var/backups/bdz-monitoring/[A-Za-z0-9_-]+', args.backup_dir):
    parser.error('expected an existing donor backup directory under /var/backups/bdz-monitoring')
root = Path(__file__).resolve().parents[1]
config = Path.home() / 'Documents/ChatGPT/bdz_basynya/ansible/vault/workload-ssh.conf'
known = root / 'ansible/.cache/proxmox-known-hosts'
services = {'prometheus': 2, 'loki': 3, 'grafana': 3}
mount = '/srv/bdz-ha'
backup_dir = args.backup_dir


def remote(node, command):
    return ['ssh', '-F', str(config), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', '-o',
            f'UserKnownHostsFile="{known}"', '-o', 'StrictHostKeyChecking=yes', '-J', f'leaf{node:02}',
            f'bdz@10.61.{node}0.11', shlex.join(['sudo', '-n', 'sh', '-ec', command])]


def check(node, command):
    subprocess.run(remote(node, command), check=True)


def transfer(node, source, owner, receive):
    with subprocess.Popen(remote(node, f'cat {shlex.quote(source)}'), stdout=subprocess.PIPE) as sender:
        try:
            subprocess.run(remote(owner, receive), stdin=sender.stdout, check=True)
        finally:
            sender.stdout.close()
        if sender.wait():
            raise RuntimeError(f'transfer from manager-{node} failed')


owners = []
for node in range(1, 4):
    result = subprocess.run(remote(node, f'mountpoint -q {mount}'))
    if result.returncode == 0:
        owners.append(node)
    elif result.returncode not in (1, 32):
        raise SystemExit(f'could not determine mount state on manager-{node}')
if len(owners) != 1:
    raise SystemExit('expected exactly one mounted DRBD owner')
owner, = owners
at_owner = f'cd {mount}; mountpoint -q .; umask 077; '
check(owner, at_owner + 'test "$(findmnt -rn -o SOURCE,FSTYPE -M /srv/bdz-ha)" = "/dev/drbd42 ext4"; '
      'test ! -e monitoring; test ! -e monitoring-migration; systemctl is-active --quiet bdz-ha-apps.target')
for service, node in services.items():
    check(node, f'test -s {backup_dir}/{service}/evidence.json; test ! -e {backup_dir}/{service}/cold.tar; '
                f'test -n "$(docker ps -q --filter label=com.docker.swarm.service.name=bdzmon_{service})"')
check(3, f'test -s {backup_dir}/grafana/grafana_admin')
check(owner, at_owner + 'mkdir -m 0700 monitoring-migration')
scale = 'docker service scale --detach=false '
try:
    check(1, scale + ' '.join(f'bdzmon_{s}=0' for s in services))
    for service, node in services.items():
        destination = f'monitoring-migration/{service}'
        archive = f'{backup_dir}/{service}/cold.tar'
        check(node, f'for attempt in $(seq 1 60); do test -z "$(docker ps -q --filter volume=bdzmon_{service})" && break; sleep 1; done; '
                    f'test -z "$(docker ps -q --filter volume=bdzmon_{service})"; umask 077; '
                    f'volume=$(docker volume inspect -f "{{{{.Mountpoint}}}}" bdzmon_{service}); '
                    f'tar --numeric-owner --xattrs --acls -cpf {archive} -C "$volume" .; '
                    f'tar --compare --xattrs --acls -f {archive} -C "$volume"')
        checksum = subprocess.check_output(remote(node, f'sha256sum {archive}'), text=True).split()[0]
        if not re.fullmatch('[a-f0-9]{64}', checksum):
            raise RuntimeError('invalid archive checksum')
        transfer(node, archive, owner, at_owner + f'mkdir {destination}; cat > {destination}.tar; '
                 f'echo "{checksum}  {destination}.tar" | sha256sum -c -; '
                 f'tar --numeric-owner --xattrs --acls -xpf {destination}.tar -C {destination}; '
                 f'tar --compare --xattrs --acls -f {destination}.tar -C {destination}; unlink {destination}.tar')
        transfer(node, f'{backup_dir}/{service}/evidence.json', owner,
                 at_owner + f'cat > monitoring-migration/{service}.evidence.json')
    transfer(3, f'{backup_dir}/grafana/grafana_admin', owner, at_owner + 'cat > monitoring-migration/grafana_admin; '
             'test -s monitoring-migration/grafana_admin; chown 472:0 monitoring-migration/grafana_admin; chmod 0400 monitoring-migration/grafana_admin')
    # Protocol C can only replicate IO submitted by the guest. Keep the ingestion WALs
    # synchronous at the ext4 boundary even when an application only calls write().
    check(owner, at_owner + 'find monitoring-migration/prometheus/wal monitoring-migration/loki/wal '
          '\\( -type d -o -type f \\) -exec chattr +S {} +')
    check(owner, at_owner + 'sync -f monitoring-migration; mv -T monitoring-migration monitoring; sync -f .')
except BaseException:
    # The new stores have not started accepting writes. Give the original stores their replicas back.
    check(1, scale + ' '.join(f'bdzmon_{s}=1' for s in services))
    raise
print(f'Cold archives verified and staged on manager-{owner}; start proxmox-observability.yml before opening access.')
