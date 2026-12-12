# The installer pulls unverified files from main, with no releases

The repo has no releases and no tags. `install.sh` downloads `sandbox_run.py` and the policy files from the raw GitHub URL of `main`. No checksum exists for them: TLS to GitHub and the state of `main` are the only protection. We keep `main` protected and merge only what passes `python3 -m unittest`. The landstrip binary is still verified by SHA-256 from its own release. A checksum of `install.sh` cannot work, because the file changes with each commit.

## Consequences

Every merge to `main` reaches every machine that reruns the installer. `SANDBOX_RUN_REF` selects another branch or commit, so a change can be tested before it reaches `main`.
