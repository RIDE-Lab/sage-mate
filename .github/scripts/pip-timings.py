"""Report phase durations only. Raw pip logs may contain private source metadata."""

import os
import re
from datetime import datetime
from pathlib import Path

log = Path(os.environ["RUNNER_TEMP"]) / "runtime-pip.log"
phases = {
    "pip": "Using pip ",
    "git clone": "Running command git clone ",
    "submodules": "Running command git submodule update",
    "resolution": "Collecting ",
    "download": "Downloading ",
    "wheel build": "Building wheel for ",
    "install": "Installing collected packages:",
}
elapsed = dict.fromkeys(phases, 0.0)
if log.exists():
    phase = None
    start = end = None
    with log.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            match = re.match(r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:[,.:]\d+)?\s+(.*)", line)
            if not match:
                continue
            end = datetime.fromisoformat(match[1])
            for label, prefix in phases.items():
                if match[2].startswith(prefix):
                    if phase is not None:
                        elapsed[phase] += (end - start).total_seconds()
                    phase, start = label, end
                    break
    if phase is not None:
        elapsed[phase] += (end - start).total_seconds()
        for label, seconds in elapsed.items():
            print(f"{label} ~{seconds:.0f}s")
