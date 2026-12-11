"""Sample actual application bodies inside one Teleport gateway. Print only timing and status."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import sys
import time

def probe(service):
    grafana = service == "grafana"
    conn = HTTPConnection("10.61.100.15", 13000 if grafana else 18080, timeout=2)
    try:
        conn.request("GET", "/api/health" if grafana else "/users/sign_in",
                     headers={"Host": service + ".teleport.gribovka.ru", "X-Forwarded-Proto": "https"})
        response = conn.getresponse()
        body = response.read()
        if response.status != 200:
            return str(response.status)
        valid = json.loads(body)["database"] == "ok" if grafana else b'user[login]' in body
        return "ok" if valid else "unexpected-body"
    except (OSError, ValueError, KeyError) as error:
        return type(error).__name__
    finally:
        conn.close()

with ThreadPoolExecutor(2) as pool:
    for _ in range(int(sys.argv[1])):
        start = time.time()
        samples = list(pool.map(probe, ["gitlab", "grafana"]))
        print(json.dumps([start, time.time(), *samples]), flush=True)
        time.sleep(max(0.1, 2 - (time.time() - start)))
