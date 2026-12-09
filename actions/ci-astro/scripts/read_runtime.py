"""Read the Astro site's exact Node and npm declarations before installation."""

import json
from pathlib import Path
import re
import sys


NUMBER = r"(?:0|[1-9][0-9]*)"
VERSION = rf"{NUMBER}\.{NUMBER}\.{NUMBER}"


def node_version(data: bytes) -> str:
    match = re.fullmatch(rf"({VERSION})(?:\r?\n)?".encode("ascii"), data)
    if not match:
        raise ValueError(".node-version must contain exactly MAJOR.MINOR.PATCH")
    return match[1].decode("ascii")


def npm_version(package: dict) -> str:
    manager = package.get("packageManager") if isinstance(package, dict) else None
    match = re.fullmatch(rf"npm@({VERSION})", manager) if isinstance(manager, str) else None
    if not match:
        raise ValueError("package.json#packageManager must be exactly npm@MAJOR.MINOR.PATCH")
    return match[1]


if __name__ == "__main__":
    try:
        node = node_version(Path(sys.argv[1]).read_bytes())
        npm = npm_version(json.loads(Path("package.json").read_bytes()))
    except (ValueError, OSError) as error:
        sys.exit(f"Invalid Astro runtime declaration: {error}")
    print(f"node={node}\nnpm={npm}")
