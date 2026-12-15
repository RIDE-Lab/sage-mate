"""Refresh the protected CI snapshot from a single locked Git revision.

Run locally from the repository root with Python 3.11+, Git and authenticated
GitHub CLI. Without --publish, verify everything without updating any secrets.
"""

import argparse
import base64
import lzma
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

REPOSITORY = "RIDE-Lab/sage-mate"
UPSTREAM = "https://github.com/RIDE-Lab/neuromem.git"
COUNT = 88


def build_snapshot():
    dependencies = tomllib.loads(Path("pyproject.toml").read_text())["project"]["dependencies"]
    requirement = re.escape(f"isage-neuromem @ git+{UPSTREAM}@") + "([0-9a-f]{40})"
    (pin,) = [m[1] for dep in dependencies if (m := re.fullmatch(requirement, dep))]
    lock = tomllib.loads(Path("uv.lock").read_text())
    (package,) = [p for p in lock["package"] if p["name"] == "isage-neuromem"]
    if package["source"]["git"] != f"{UPSTREAM}?rev={pin}#{pin}":
        raise ValueError("NeuroMem pin differs from uv.lock")

    with tempfile.TemporaryDirectory() as root:
        def git(*args):
            return subprocess.check_output(["git", "-C", root, *args])

        git("init", "--bare", "--quiet")
        git("fetch", "--quiet", "--no-tags", "--depth=1", UPSTREAM, f"{pin}:refs/heads/pinned")
        git("symbolic-ref", "HEAD", "refs/heads/pinned")
        git("fsck", "--strict", "--full")
        if git("rev-parse", "HEAD").strip().decode() != pin or git(
            "rev-list", "--count", "--all"
        ).strip() != b"1":
            raise ValueError("Expected exactly one pinned commit")
        packed = git("pack-objects", "--stdout", "--all", "--compression=0",
                     "--no-reuse-object", "--no-reuse-delta")
    return pin, base64.b64encode(lzma.compress(packed, preset=7))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    pin, data = build_snapshot()
    # Stay below both the encrypted request limit and per-process env limits.
    size = (len(data) + COUNT - 1) // COUNT
    if size > 35600 or (COUNT - 1) * size >= len(data):
        raise ValueError("Snapshot size outside supported range. No secrets changed.")
    print(f"Verified NeuroMem {pin}, {len(data)} encoded bytes")
    if not args.publish:
        return
    for n in range(COUNT):
        # Pass private data on stdin. Never include source or credentials in argv.
        subprocess.run(
            ["gh", "secret", "set", f"NEUROMEM_PIN_{n:02}", "--repo", REPOSITORY,
             "--env", "twin-runtime-ci"],
            input=data[n * size:(n + 1) * size], check=True,
        )


if __name__ == "__main__":
    main()
