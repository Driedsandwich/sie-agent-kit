#!/usr/bin/env bash
# Run from the repository root. Requires uv on PATH; all managed files remain local.
set -euo pipefail
source measure/env.sh
uv venv --python 3.12 --seed measure/.venv
# pip-compatible install, as in the README native quickstart; choose CPU PyTorch wheels.
uv pip install --python measure/.venv/bin/python \
  --index https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match \
  -r measure/requirements-cpu.lock
