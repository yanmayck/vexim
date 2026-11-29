"""Extract the OpenROAD and Yosys installation from the pinned ORFS OCI layer."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import tarfile
from urllib.request import Request, urlopen

LAYER = "2fb442c3b67f3eecc779ae013b7175147ad6b0282001c4050bb9e1d9b2c72b78"
PREFIX = "OpenROAD-flow-scripts/tools/install"
REPOSITORY = "openroad/orfs"


def fetch(output):
    output.mkdir(parents=True, exist_ok=True)
    archive = output / f"{LAYER}.tar.gz"
    if not archive.exists():
        with urlopen("https://auth.docker.io/token?service=registry.docker.io"
                     f"&scope=repository:{REPOSITORY}:pull") as response:
            token = json.load(response)["token"]
        request = Request(f"https://registry-1.docker.io/v2/{REPOSITORY}/blobs/sha256:{LAYER}")
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        scratch = archive.with_suffix(".partial")
        digest = sha256()
        with urlopen(request) as response, scratch.open("wb") as stream:
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                digest.update(chunk)
                stream.write(chunk)
        if digest.hexdigest() != LAYER:
            raise ValueError(f"Digest mismatch for {scratch}")
        scratch.replace(archive)
    else:
        digest = sha256()
        with archive.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != LAYER:
            raise ValueError(f"Digest mismatch for {archive}")
    with tarfile.open(archive) as layer:
        members = [m for m in layer.getmembers() if m.name.startswith(PREFIX + "/")]
        layer.extractall(path=output, members=members, filter="data")
    print(output / PREFIX)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    fetch(parser.parse_args().output.resolve())
