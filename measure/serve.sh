#!/usr/bin/env bash
set -euo pipefail
source measure/env.sh
model_ids=$(measure/.venv/bin/python -c \
  'import json, sys; print(",".join(dict.fromkeys(c["model"] for c in json.load(open(sys.argv[1])).values())))' \
  "${SIE_MODEL_FILE:-measure/models.json}")
exec measure/.venv/bin/sie-server serve --device cpu --host 127.0.0.1 --no-remote-serving \
  --models "$model_ids" "$@"
