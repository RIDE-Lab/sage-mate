#!/usr/bin/env bash
# Reassemble only on GitHub-hosted, environment-authorized runners. Each
# step stays below the Linux process environment size limit.
set -euo pipefail
umask 077
part=$1
packed="$RUNNER_TEMP/neuromem.pack.xz.b64"
if [[ "$part" == 1 ]]; then
    : > "$packed"
fi
for ((n=(part-1)*22; n<part*22; n++)); do
    printf -v key 'NEUROMEM_PIN_%02d' "$n"
    printf '%s' "${!key:?Incomplete private dependency snapshot}" >> "$packed"
    unset "$key"
done
if [[ "$part" != 4 ]]; then exit 0; fi
trap 'rm -f "$packed"' EXIT

pin=$(python3 -I - <<'PY'
import re
import tomllib
from pathlib import Path

deps = tomllib.loads(Path("pyproject.toml").read_text())["project"]["dependencies"]
pattern = r"isage-neuromem @ git\+https://github\.com/RIDE-Lab/neuromem\.git@([0-9a-f]{40})"
(pin,) = [m[1] for dep in deps if (m := re.fullmatch(pattern, dep))]
print(pin)
PY
)
mirror=$(mktemp -d "$RUNNER_TEMP/twin-neuromem.XXXXXXXX")
git init --quiet --bare "$mirror"
base64 --decode "$packed" | xz -dc | git -C "$mirror" index-pack --stdin > /dev/null
printf '%s\n' "$pin" > "$mirror/shallow"
git -C "$mirror" update-ref refs/heads/pinned "$pin"
git -C "$mirror" symbolic-ref HEAD refs/heads/pinned
git -C "$mirror" fsck --strict --full --no-progress
test "$(git -C "$mirror" rev-list --count --all)" = 1
origin=https://github.com/RIDE-Lab/neuromem.git
git config --global url."file://$mirror".insteadOf "$origin"
# pip initializes every submodule recursively, including benchmark repos.
# NeuroMem only packages sage.neuromem. Scope this exclusion to its clone,
# so the Twin deployment receipt submodule and all other repos are unaffected.
git config --file "$mirror/package.config" submodule.active ':(exclude)third_party/**'
git config --global "includeIf.hasconfig:remote.*.url:$origin.path" "$mirror/package.config"
echo "Verified pinned NeuroMem commit $pin"
