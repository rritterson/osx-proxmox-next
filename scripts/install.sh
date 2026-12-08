#!/usr/bin/env bash
# Compatibility entry point for the same inspected, revision-pinned bootstrap.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
if [[ ! -f "$root/install.sh" || ! -d "$root/.git" ]]; then
  printf '%s\n' 'Run from the reviewed detached Git checkout. See security/INSTALL.md.' >&2
  exit 1
fi
exec /bin/bash "$root/install.sh" "$@"
