#!/bin/bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Run Academy lifecycle operations as root." >&2; exit 1; }
cd /usr/lib/linux-academy
install -d -o root -g root -m 0755 /run/linux-academy-locks
exec 9>/run/linux-academy-locks/lifecycle.lock
flock 9
command=$1
shift

case "$command" in
    accounts)
        for group in academy-content academy-evidence; do
            getent group "$group" >/dev/null || groupadd --system "$group"
        done
        for user in academy-web academy-learner academy-validator; do
            home=/nonexistent
            [[ $user != academy-learner ]] || home=/srv/academy/home
            getent passwd "$user" >/dev/null ||
                useradd --system --user-group --no-create-home --home-dir "$home" --shell /usr/sbin/nologin "$user"
            entry=$(getent passwd "$user")
            IFS=: read -r _ _ uid gid _ actual_home shell <<< "$entry"
            [[ $uid -gt 0 && $actual_home == "$home" && $shell == /usr/sbin/nologin &&
                $(id -gn "$user") == "$user" && $(id -G "$user") == "$gid" &&
                $(passwd -S "$user" | cut -d ' ' -f 2) == L ]] ||
                { echo "Unexpected account configuration for $user" >&2; exit 1; }
        done
        ;;
    install|install-existing)
        systemctl start srv-academy.mount
        mountpoint -q /srv/academy
        /usr/bin/python3 -B -m academy.distribution_admin "$command" "${1:-linux-academy}"
        ;;
    remove)
        if [[ -f "/var/lib/linux-academy-content/$1.ready" ]]; then
            systemctl stop 'linux-academy-validator@*.service'
            if [[ $1 == linux-academy ]]; then
                systemctl stop 'linux-academy-pty@*.service'
            fi
            systemctl start srv-academy.mount
            mountpoint -q /srv/academy
            /usr/bin/python3 -B -m academy.distribution_admin remove "$1"
        fi
        ;;
    *)
        exit 2
        ;;
esac
