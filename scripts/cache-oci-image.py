"""Package a pinned linux/amd64 OCI image for docker load on an offline host."""
import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request


class Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlsplit(req.full_url).netloc != urlsplit(newurl).netloc:
            redirected.remove_header("Authorization")
        return redirected


opener = build_opener(Redirect())
reference, directory = sys.argv[1:]
cache = Path(directory).resolve()
cache.mkdir(mode=0o700, parents=True, exist_ok=True)
blobs = cache / "blobs"
blobs.mkdir(exist_ok=True)
stem = hashlib.sha256(reference.encode()).hexdigest()
archive, metadata = cache / (stem + ".tar"), cache / (stem + ".json")
registry, repository = reference.split("@")[0].split("/", 1)
repository = repository.rsplit(":", 1)[0]
if registry == "docker.io":
    registry = "registry-1.docker.io"
    if "/" not in repository:
        repository = "library/" + repository
base = "https://" + registry + "/v2/" + repository
headers = {"Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"}


def fetch(url, extra=None):
    combined = {**headers, **(extra or {})}
    try:
        return opener.open(Request(url, headers=combined), timeout=45)
    except HTTPError as error:
        if error.code != 401:
            raise
        challenge = error.headers.get("WWW-Authenticate", "")
        fields = dict(re.findall(r'(\w+)="([^"]+)"', challenge))
        if not challenge.lower().startswith("bearer ") or not fields.get("realm", "").startswith("https://"):
            raise
        query = urlencode({k: fields[k] for k in ("service", "scope") if k in fields})
        token_request = Request(fields["realm"] + "?" + query)
        if registry == "containers-bdz-7c2b32ba.cr.cloud.ru":
            if urlsplit(fields["realm"]).netloc != "id.cloud.ru":
                raise ValueError("Unexpected token endpoint for Cloud.ru")
            credentials = os.environ["AUTH_KEY_ID"] + ":" + os.environ["AUTH_SECRET"]
            token_request.add_header("Authorization", "Basic " + base64.b64encode(credentials.encode()).decode())
        with opener.open(token_request, timeout=30) as reply:
            auth = json.load(reply)
        headers["Authorization"] = "Bearer " + (auth.get("token") or auth["access_token"])
        return opener.open(Request(url, headers={**combined, **headers}), timeout=45)


def store_blob(entry):
    algorithm, digest = entry["digest"].split(":")
    if algorithm != "sha256" or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Unsupported blob digest")
    dest = blobs / digest
    with (blobs / (digest + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if dest.exists() and dest.stat().st_size == entry["size"]:
            return dest
        part = blobs / (digest + ".part")
        with part.open("ab+") as out:
            failures = 0
            while out.tell() < entry["size"]:
                start = out.tell()
                end = min(start + 8 * 1024**2, entry["size"]) - 1
                try:
                    with fetch(base + "/blobs/" + entry["digest"], {"Range": f"bytes={start}-{end}"}) as reply:
                        if reply.status == 206:
                            if reply.headers.get("Content-Range", "").split("/")[0] != f"bytes {start}-{end}":
                                raise ValueError("Unexpected blob range")
                        elif reply.status == 200:
                            out.seek(0)
                            out.truncate()
                        else:
                            raise ValueError("Unexpected blob response")
                        while chunk := reply.read(256 * 1024):
                            out.write(chunk)
                            if out.tell() > entry["size"]:
                                raise ValueError("Oversized blob")
                        out.flush()
                        if out.tell() <= start and reply.status == 206:
                            raise OSError("Empty blob response")
                        failures = 0
                except (OSError, EOFError, URLError) as exc:
                    failures += 1
                    if failures >= 4:
                        raise RuntimeError(f"Unable to fetch blob {digest[:12]}: {type(exc).__name__}") from None
                    time.sleep(failures)
            out.seek(0)
            checksum = hashlib.sha256()
            while chunk := out.read(1024**2):
                checksum.update(chunk)
        if checksum.hexdigest() != digest:
            part.unlink()
            raise ValueError("Blob checksum mismatch " + digest)
        os.replace(part, dest)
    return dest


with (cache / (stem + ".lock")).open("a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if not archive.exists() or not metadata.exists():
        digest = reference.rsplit("@", 1)[-1]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError("A pinned architecture-specific manifest is required")
        with fetch(base + "/manifests/" + digest) as reply:
            raw = reply.read()
        if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("Manifest checksum mismatch")
        manifest = json.loads(raw)
        config = store_blob(manifest["config"])
        layers = [store_blob(layer) for layer in manifest["layers"]]
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            candidate = Path(tmp) / "image.tar"
            with tarfile.open(candidate, "w") as tar:
                tar.add(config, arcname=config.name + ".json")
                for layer in dict.fromkeys(layers):
                    tar.add(layer, arcname=layer.name + ".tar.gz")
                tags = [reference.split("@")[0]]
                body = json.dumps([{"Config": config.name + ".json", "RepoTags": tags, "Layers": [l.name + ".tar.gz" for l in layers]}]).encode()
                item = tarfile.TarInfo("manifest.json")
                item.size = len(body)
                tar.addfile(item, io.BytesIO(body))
            info = Path(tmp) / "metadata.json"
            info.write_text(json.dumps({"id": manifest["config"]["digest"], "digest": digest, "archive": str(archive)}))
            os.replace(candidate, archive)
            os.replace(info, metadata)
    result = json.loads(metadata.read_text())
    result["archive"] = str(archive)
    print(json.dumps(result))
