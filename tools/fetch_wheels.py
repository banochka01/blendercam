"""Downloads the PyAV wheel named in the manifest, pinned by hash."""
import hashlib
import json
import pathlib
import urllib.request

NAME = "av-19.1.0-cp312-abi3-win_amd64.whl"
SHA256 = "08f65c244f6101d295d0562d7fccec842322c6835559054408d5a07a47b85bd7"
TARGET = pathlib.Path(__file__).parent.parent / "addon/blendercam/wheels" / NAME

if not TARGET.exists():
    with urllib.request.urlopen("https://pypi.org/pypi/av/19.1.0/json", timeout=60) as r:
        url = next(f["url"] for f in json.load(r)["urls"] if f["filename"] == NAME)
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise SystemExit("hash mismatch")
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_bytes(data)
print(TARGET)
