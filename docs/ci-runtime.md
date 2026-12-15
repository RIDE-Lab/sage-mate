# Twin runtime CI

GitHub-hosted runners run the installation and full Python jobs on pushes
to main and on authorized manual dispatches. The protected environment
`twin-runtime-ci` must allow only the main branch during normal operation.
Do not add pull request refs or tags. Pull requests run lint, provenance,
frontend, model discovery, public probe and Ascend contract checks without
private source. A successful PR check alone does not qualify a runtime build.

## Updating the private dependency

The environment holds a compressed, single-commit Git pack split across
88 encrypted environment secrets. The pack contains the full tree of the
pinned revision and no parent history. The runner verifies Git object
integrity and resolves the exact commit from pyproject.toml before pip runs.
No GitHub user credential is needed on the runner. Keep the environment
restricted and never cache or upload the reconstructed repository.

1. Review the new pin in pyproject.toml and uv.lock on a trusted local
   checkout. Authenticate Git locally with read access to NeuroMem and
   authenticate GitHub CLI with permission to update the Twin environment.
2. Run `python .github/scripts/refresh-neuromem.py` locally with Python 3.11
   or newer. This only reads the dependency and checks that the pack fits.
3. Coordinate the update with the pin change. Avoid concurrent runtime
   workflows during the refresh. Run
   `python .github/scripts/refresh-neuromem.py --publish` from the reviewed
   checkout. Uploads are sequential. A partial update fails validation.
   If interrupted, repeat the whole command.
4. Verify both runtime jobs on the same revision using the CI workflow.
   Confirm the logged commit matches the pin and that installation and
   tests both complete. An unavailable or stale pack must block the build.

For rollback, restore the old pin and lock together, regenerate all parts
from that revision and rerun CI. When retiring this workflow, remove the
`NEUROMEM_PIN_00` through `NEUROMEM_PIN_87` secrets from this environment.
