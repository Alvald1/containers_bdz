"""Sample actual application bodies inside one Teleport gateway. Print only timing and status."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
import json
import signal
import sys
import threading
import time

def probe(service, timeout):
    grafana = service == "grafana"
    conn = HTTPConnection("10.61.100.15", 13000 if grafana else 18080, timeout=timeout)
    try:
        conn.request("GET", "/api/health" if grafana else "/users/sign_in",
                     headers={"Host": service + ".teleport.gribovka.ru", "X-Forwarded-Proto": "https"})
        response = conn.getresponse()
        body = response.read()
        if response.status != 200:
            return str(response.status)
        valid = json.loads(body)["database"] == "ok" if grafana else b'user[login]' in body
        return "ok" if valid else "unexpected-body"
    except (OSError, HTTPException, ValueError, KeyError) as error:
        return type(error).__name__
    finally:
        conn.close()

def sample_rollout(service, lock):
    while True:
        start = time.time()
        clock = time.monotonic()
        status = probe(service, timeout=None)
        elapsed = time.monotonic() - clock
        with lock:
            print(json.dumps([start, time.time(), service, status, elapsed]), flush=True)
        time.sleep(max(0.1, 2 - elapsed))


if sys.argv[1] == "--rollout":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    lock = threading.Lock()
    with ThreadPoolExecutor(2) as pool:
        workers = [pool.submit(sample_rollout, service, lock) for service in ("gitlab", "grafana")]
        for worker in workers:
            worker.result()
else:
    # Preserve the paired, bounded measurements used by the power-off drill.
    with ThreadPoolExecutor(2) as pool:
        for _ in range(int(sys.argv[1])):
            start = time.time()
            samples = list(pool.map(probe, ["gitlab", "grafana"], [2, 2]))
            print(json.dumps([start, time.time(), *samples]), flush=True)
            time.sleep(max(0.1, 2 - (time.time() - start)))
