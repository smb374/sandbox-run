set shell := ["bash", "-euo", "pipefail", "-c"]

format:
    ruff format .

lint:
    shellcheck install.sh

typecheck:
    mypy sandbox_run.py

test-one name:
    python3 -m unittest {{name}}

test:
    python3 -m unittest
