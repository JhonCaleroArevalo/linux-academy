#!/bin/bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Run the updater as root." >&2; exit 1; }
cd -- "$(dirname -- "$0")/.."
install -d -o root -g root -m 0755 /run/linux-academy-locks
exec 9>/run/linux-academy-locks/lifecycle.lock
flock --nonblock 9
(cd deploy && ./web-runtime.sh install)
install -d -m 0755 /run/linux-academy-maintenance
barrier=/run/linux-academy-maintenance/linux-academy-portable
trap 'rm -f -- "$barrier"' EXIT
install -m 0644 /dev/null "$barrier"
/usr/bin/python3 -B deploy/update.py
