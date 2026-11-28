#!/bin/sh
set -eu

# Allow `docker run IMAGE migrate ...`, `docker run IMAGE serve ...`, etc. to
# invoke the console script without requiring an explicit "usage-metering".
case "${1:-}" in
  serve|migrate|validate|create-key|export|retention|demo|version)
    exec usage-metering "$@"
    ;;
  "")
    exec usage-metering serve --config "${PAI_CONFIG_FILE:-/app/config.yaml}" --host 0.0.0.0
    ;;
  *)
    exec "$@"
    ;;
esac