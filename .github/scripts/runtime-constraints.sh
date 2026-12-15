#!/usr/bin/env bash
set -euo pipefail
# Keep pip on the registry versions selected by the project lock. Git pins
# and the quickstart build toolchain are managed by quickstart itself.
constraints="$RUNNER_TEMP/runtime-constraints.txt"
python - "$constraints" <<'PY'
import sys
import tomllib
from pathlib import Path

packages = tomllib.loads(Path("uv.lock").read_text())["package"]
with Path(sys.argv[1]).open("w") as out:
    for pkg in packages:
        if "registry" in pkg["source"] and pkg["name"] not in {"pip", "setuptools", "wheel"}:
            print(f"{pkg['name']}=={pkg['version']}", file=out)
PY
torch_version=$(sed -n 's/^torch==//p' "$constraints")
test -n "$torch_version"
# Pip resolves transitive dependencies as part of the real quickstart install.
python -m pip install --no-deps --index-url https://download.pytorch.org/whl/cpu "torch==$torch_version+cpu"
echo "PIP_CONSTRAINT=$constraints" >> "$GITHUB_ENV"
echo "PIP_LOG=$RUNNER_TEMP/runtime-pip.log" >> "$GITHUB_ENV"
echo "CMAKE_BUILD_PARALLEL_LEVEL=2" >> "$GITHUB_ENV"
