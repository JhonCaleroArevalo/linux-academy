#!/bin/bash
set -euo pipefail
[[ $EUID -eq 0 && ${1:-} == --keep-data && $# -eq 1 ]] || {
    echo "Usage (as root): $0 --keep-data" >&2
    exit 2
}
install -d -o root -g root -m 0755 /run/linux-academy-locks
exec 9>/run/linux-academy-locks/lifecycle.lock
flock --nonblock 9
[[ -d /opt/linux-academy/academy ]] || { echo "Academy is not installed." >&2; exit 1; }
[[ $(systemctl show linux-academy-web.service -p WorkingDirectory --value) == /opt/linux-academy ]] ||
    { echo "The portable runtime is not the selected Academy profile." >&2; exit 1; }

install -d -m 0755 /run/linux-academy-maintenance
barrier=/run/linux-academy-maintenance/linux-academy-portable
trap 'test ! -e "$barrier" || unlink "$barrier"' EXIT
install -m 0644 /dev/null "$barrier"

check_attempts() (
    cd /opt/linux-academy
    /usr/bin/python3 -B - <<'PYIDLE'
from contextlib import closing
from pathlib import Path
import sqlite3

from academy.migrations import require_idle_ranked

database = Path("/var/lib/linux-academy/academy.sqlite")
if database.is_file():
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as connection:
        require_idle_ranked(connection)
PYIDLE
)
check_attempts

backup=$(mktemp -d /var/backups/linux-academy-removed.XXXXXXXX)
services=(linux-academy-web.service linux-academy-pty.socket linux-academy-validator.socket)
units=("${services[@]}" linux-academy-pty@.service linux-academy-validator@.service srv-academy.mount)
running=()
for unit in "${services[@]}"; do
    if systemctl is-active --quiet "$unit"; then running+=("$unit"); fi
done
systemctl stop "${services[@]}"
systemctl stop 'linux-academy-pty@*.service' 'linux-academy-validator@*.service'
if ! check_attempts; then
    if (( ${#running[@]} )); then
        systemctl start "${running[@]}"
    fi
    exit 1
fi
(cd /opt/linux-academy && /usr/bin/python3 -B -m academy.resources remove)
systemctl stop srv-academy.mount
systemctl disable linux-academy-web.service linux-academy-pty.socket linux-academy-validator.socket srv-academy.mount
mkdir -- "$backup/units"
for unit in "${units[@]}"; do
    mv -- "/etc/systemd/system/$unit" "$backup/units/"
done
if [[ -d /etc/systemd/system/linux-academy-web.service.d ]]; then
    mv -- /etc/systemd/system/linux-academy-web.service.d "$backup/units/"
fi
mv -- /opt/linux-academy "$backup/"
systemctl daemon-reload
printf 'Academy runtime removed. Backup: %s\n' "$backup"
echo 'Progress, credentials, learner storage and account identities were retained.'
