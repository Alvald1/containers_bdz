"""Populate the controller's offline Docker archives from pinned amd64 manifests."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

root = Path(__file__).resolve().parents[1]
spec = json.loads((root / "ansible/proxmox-images.json").read_text())
cache = root / "ansible/.cache/proxmox-images"
cache.mkdir(parents=True, mode=0o700, exist_ok=True)
helper = root / "scripts/cache-oci-image.py"


def archive_matches(path, expected):
    if not path.is_file():
        return False
    with tarfile.open(path) as tar:
        manifest, = json.load(tar.extractfile("manifest.json"))
        contents = tar.extractfile(manifest["Config"]).read()
        return "sha256:" + hashlib.sha256(contents).hexdigest() == expected


for name, image in spec.items():
    target = cache / (name + ".tar")
    if archive_matches(target, image["config"]):
        continue
    reference = image["reference"]
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        tmp = Path(tmp)
        stage = tmp / "image.tar"
        info = subprocess.check_output([sys.executable, str(helper), reference, str(cache / "range-cache")])
        os.link(json.loads(info)["archive"], stage)
        if not archive_matches(stage, image["config"]):
            sys.exit(f"Unexpected image config for {name}")
        os.replace(stage, target)
    print("cached", name)
