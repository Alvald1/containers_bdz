#!/usr/bin/env python3
"""Capture the original monitoring volumes and prove their history on a private restore."""
import argparse
import base64
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.parse import urlencode


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def output(*args):
    return run(*args, stdout=subprocess.PIPE).stdout


def container(service):
    return output('docker', 'ps', '-q', '--filter', f'label=com.docker.swarm.service.name=bdzmon_{service}').decode().strip()


def response(cid, path, headers=()):
    pid = output('docker', 'inspect', '-f', '{{.State.Pid}}', cid).decode().strip()
    # Header data travels over stdin. Passwords never enter process arguments or stdout.
    raw = run('nsenter', '-t', pid, '-n', 'curl', '--max-time', '5', '-fsS', '-H', '@-', path,
              input=b'\n'.join(headers), stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout
    return json.loads(raw)


def historical_result(service, cid, anchor):
    if service == 'prometheus':
        query = urlencode(dict(query='up{job="prometheus"}', start=anchor-180, end=anchor, step=30))
        series = response(cid, 'localhost:9090/api/v1/query_range?' + query)['data']['result']
        assert series and all(row['values'] for row in series), 'no historical Prometheus samples'
        return series
    query = urlencode(dict(query='{job="docker"}', start=(anchor-180)*10**9, end=anchor*10**9, limit=10, direction='forward'))
    streams = response(cid, 'localhost:3100/loki/api/v1/query_range?' + query)['data']['result']
    assert streams and all(row['values'] for row in streams), 'no historical Loki records'
    return sorted(streams, key=lambda x: json.dumps(x['stream'], sort_keys=True))


def grafana_result(cid, secret):
    auth = [b'Authorization: Basic ' + base64.b64encode(b'admin:' + secret.read_bytes().strip())]
    user = response(cid, 'localhost:3000/api/user', auth)
    board = response(cid, 'localhost:3000/api/dashboards/uid/bdz-swarm', auth)['dashboard']
    assert user['login'] == 'admin' and user['isGrafanaAdmin'] and board['uid'] == 'bdz-swarm'
    return [user['id'], user['login'], board['uid'], board['title'], board['panels']]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('service', choices=['grafana', 'prometheus', 'loki'])
parser.add_argument('destination', type=Path)
args = parser.parse_args()
service = args.service
original = container(service)
if not original:
    raise SystemExit('original service must run on this host')
os.umask(0o077)
root = args.destination / service
root.mkdir(parents=True, mode=0o700, exist_ok=False)
source = Path(output('docker', 'volume', 'inspect', '-f', '{{.Mountpoint}}', 'bdzmon_' + service).decode().strip())
backup = root / 'data'
secret = root / 'grafana_admin'
anchor = int(time.time()) - 300
if service == 'grafana':
    with secret.open('xb') as f:
        run('docker', 'exec', original, 'cat', '/run/secrets/grafana_admin', stdout=f)
    baseline = grafana_result(original, secret)
    run('rsync', '-a', '--exclude=/grafana.db*', str(source) + '/', str(backup) + '/')
    with sqlite3.connect(f'file:{source}/grafana.db?mode=ro', uri=True) as db, sqlite3.connect(backup / 'grafana.db') as dst:
        db.backup(dst)
        assert dst.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert dst.execute('select count(*) from user').fetchone()[0] > 0
    shutil.copystat(source / 'grafana.db', backup / 'grafana.db')
    st = (source / 'grafana.db').stat()
    os.chown(backup / 'grafana.db', st.st_uid, st.st_gid)
else:
    baseline = historical_result(service, original, anchor)
    # WAL files are mutable. A successful independent replay below is required for this online backup.
    run('rsync', '-a', str(source) + '/', str(backup) + '/')
config = Path('/opt/containers-bdz/observability-ha')
images = {'grafana': 'grafana/grafana:12.3.2', 'prometheus': 'prom/prometheus:v3.10.0', 'loki': 'grafana/loki:3.6.3'}
mounts = {'grafana': '/var/lib/grafana', 'prometheus': '/prometheus', 'loki': '/loki'}
with ExitStack() as cleanup:
    tmp = cleanup.enter_context(tempfile.TemporaryDirectory(prefix='restore-', dir=root))
    network = 'none'
    if service == 'loki':
        # Memberlist needs an interface with an address even in single-process mode.
        network = Path(tmp).name
        run('docker', 'network', 'create', '--internal', network, stdout=subprocess.DEVNULL)
        cleanup.callback(run, 'docker', 'network', 'rm', network, stdout=subprocess.DEVNULL)
    restore = Path(tmp) / 'data'
    run('cp', '-a', backup, restore)
    options = ['--network=' + network, '--memory=512m', '-v', f'{restore}:{mounts[service]}']
    command = []
    if service == 'loki':
        options += ['-v', f'{config}/loki.yml:/etc/loki/bdz.yml:ro']
        command = ['-config.file=/etc/loki/bdz.yml']
    if service == 'prometheus':
        options += ['-v', f'{config}/prometheus.yml:/etc/prometheus/prometheus.yml:ro']
        command = ['--config.file=/etc/prometheus/prometheus.yml', '--storage.tsdb.path=/prometheus']
    cid = output('docker', 'run', '-d', *options, images[service], *command).decode().strip()
    try:
        for attempt in range(75):
            try:
                sample = grafana_result(cid, secret) if service == 'grafana' else historical_result(service, cid, anchor)
                if digest(sample) == digest(baseline):
                    break
            except (subprocess.CalledProcessError, ValueError, KeyError, AssertionError):
                pass
            if output('docker', 'inspect', '-f', '{{.State.Running}}', cid).strip() != b'true':
                raise RuntimeError(f'{service}: isolated restore process terminated')
            time.sleep(2)
        else:
            raise RuntimeError(f'{service}: restored API failed to reproduce the live baseline')
    finally:
        run('docker', 'rm', '-f', cid, stdout=subprocess.DEVNULL)
record = {'service': service, 'time': anchor, 'sha256': digest(baseline)}
(root / 'evidence.json').write_text(json.dumps(record) + '\n')
print(service, 'isolated restore verified', root)
