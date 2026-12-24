#!/bin/zsh
set -euo pipefail
exec python3 -I -B -- "${0:A:h}/local_search.py" "$@"
