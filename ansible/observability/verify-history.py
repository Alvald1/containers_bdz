#!/usr/bin/env python3
"""Read the original history through the current Grafana frontend on the storage owner."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('expected_nodes', nargs='*', help='surviving hostnames expected to supply recent metrics and logs')
parser.add_argument('--after', type=int, default=0, help='require samples produced after this Unix timestamp')
parser.add_argument('--log-marker', help='require this text in a new log from each expected node')
args = parser.parse_args()
expected = set(args.expected_nodes)
root = Path('/srv/bdz-ha/monitoring')
auth = base64.b64encode(b'admin:' + (root / 'grafana_admin').read_bytes().strip()).decode()


def get(path, params=None):
    url = 'http://127.0.0.1:3000' + path
    if params:
        url += '?' + urlencode(params)
    request = Request(url, headers={'Authorization': 'Basic ' + auth})
    with urlopen(request, timeout=8) as response:
        return json.load(response)


for service in ['grafana', 'prometheus', 'loki']:
    record = json.loads((root / (service + '.evidence.json')).read_text())
    anchor = record['time']
    if service == 'grafana':
        user = get('/api/user')
        board = get('/api/dashboards/uid/bdz-swarm')['dashboard']
        assert user['isGrafanaAdmin']
        result = [user['id'], user['login'], board['uid'], board['title'], board['panels']]
    elif service == 'prometheus':
        result = get('/api/datasources/proxy/uid/prometheus/api/v1/query_range',
                     dict(query='up{job="prometheus"}', start=anchor-180, end=anchor, step=30))['data']['result']
    else:
        streams = get('/api/datasources/proxy/uid/loki/loki/api/v1/query_range',
                      dict(query='{job="docker"}', start=(anchor-180)*10**9, end=anchor*10**9,
                           limit=10, direction='forward'))['data']['result']
        result = sorted(streams, key=lambda x: json.dumps(x['stream'], sort_keys=True))
    assert hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() == record['sha256'], service
    print(service, 'pre-migration data matched')

now = int(time.time())
metrics = get('/api/datasources/proxy/uid/prometheus/api/v1/query',
              dict(query='timestamp(node_time_seconds)'))['data']['result']
fresh_metrics = sorted(x['metric']['instance'] for x in metrics if float(x['value'][1]) >= max(now - 100, args.after))
# Ask Loki for the latest record from each observed node independently.
logs = []
for node in fresh_metrics:
    query = '{job="docker",node=' + json.dumps(node) + '}'
    if args.log_marker:
        query += ' |= ' + json.dumps(args.log_marker)
    streams = get('/api/datasources/proxy/uid/loki/loki/api/v1/query_range',
                  dict(query=query,
                       start=max(now-180, args.after)*10**9, end=now*10**9, limit=1))['data']['result']
    if streams:
        logs.append(node)
print('Metric samples within 100 seconds:', ', '.join(fresh_metrics))
print('Log samples within 180 seconds:', ', '.join(logs))
if missing := expected.difference(fresh_metrics):
    raise SystemExit('Missing recent metrics: ' + ', '.join(sorted(missing)))
if missing := expected.difference(logs):
    raise SystemExit('Missing recent logs: ' + ', '.join(sorted(missing)))
