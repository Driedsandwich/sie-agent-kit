#!/usr/bin/env bash
set -euo pipefail
source measure/env.sh
exec measure/.venv/bin/sie-server serve --device cpu --host 127.0.0.1 --no-remote-serving \
  --models knowledgator/gliclass-multilang-mini,urchade/gliner_small-v2.1,cross-encoder/ms-marco-MiniLM-L-6-v2,knowledgator/opir-edge-v1.0 "$@"
