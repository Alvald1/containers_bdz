"""Load a cached Docker archive into the target guest and verify its image ID."""
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile

path = Path(sys.argv[1])
ssh = ["ssh", "-o", "BatchMode=yes", *shlex.split(sys.argv[2]), sys.argv[3]]
with tarfile.open(path) as archive:
    manifest, = json.load(archive.extractfile("manifest.json"))
    tag, = manifest["RepoTags"]
    config = archive.extractfile(manifest["Config"]).read()
    expected = "sha256:" + hashlib.sha256(config).hexdigest()

# Docker 29's containerd store can report a manifest ID instead of the config digest.
verifier = (Path(__file__).resolve().parents[2] / "bdz_basynya/ansible/files/services/image-id.py").read_bytes()
check = shlex.join(["sudo", "-n", "python3", "-", tag, expected])
if subprocess.run([*ssh, check], input=verifier).returncode:
    with path.open("rb") as source:
        subprocess.run([*ssh, "sudo -n docker image load --quiet"], stdin=source, check=True)
    subprocess.run([*ssh, check], input=verifier, check=True)
    print("loaded", tag, expected)
else:
    print("present", tag, expected)
