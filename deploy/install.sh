#!/bin/bash
set -euo pipefail

usage() {
    echo "Usage (as root): $0" >&2
    echo "                 $0 HTTPS_ORIGIN BIND_IP TRUSTED_PROXY_IP" >&2
    echo "                 $0 --direct HTTPS_ORIGIN BIND_IP CERTIFICATE PRIVATE_KEY" >&2
    exit 2
}

[[ $EUID -eq 0 ]] || usage
mode=proxy
if [[ $# == 0 ]]; then
    mode=http
elif [[ ${1:-} == --direct ]]; then
    [[ $# -eq 5 ]] || usage
    mode=direct
    shift
    certificate="$(realpath -e -- "$3")"
    private_key="$(realpath -e -- "$4")"
    shift_count=2
else
    [[ $# -eq 3 ]] || usage
    shift_count=3
fi
cd -- "$(dirname -- "$0")/.."
if [[ $mode != http ]]; then
    configuration="$(/usr/bin/python3 -B -m academy.config "${@:1:shift_count}")"
    read -r origin bind proxy <<< "$configuration"
fi
. /etc/os-release
[[ $ID == debian && $VERSION_ID == 13 ]] || { echo "Debian 13 is required." >&2; exit 1; }
[[ -r /sys/fs/cgroup/cgroup.controllers ]] || { echo "cgroup v2 is required." >&2; exit 1; }
missing=()
while IFS= read -r package; do
    status=$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || :)
    [[ $status == installed ]] || missing+=("$package")
done < deploy/debian13-packages.txt
if (( ${#missing[@]} )); then
    printf 'Missing Debian packages: %s\n' "${missing[*]}" >&2
    exit 1
fi
for binary in mkfs.ext4 fallocate systemctl install useradd; do command -v "$binary" >/dev/null; done

if [[ $mode == direct ]]; then
    /usr/bin/python3 - "$certificate" "$private_key" <<'PYTLS'
import ssl
import sys

context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(sys.argv[1], sys.argv[2])
PYTLS
fi

units=(linux-academy-web.service linux-academy-pty.socket linux-academy-pty@.service linux-academy-validator.socket linux-academy-validator@.service srv-academy.mount)
for path in /opt/linux-academy /etc/linux-academy /var/lib/linux-academy /var/lib/linux-academy-storage /srv/academy; do
    if [[ -e $path || -L $path ]]; then
        echo "Existing installation path: $path" >&2
        exit 1
    fi
done
/usr/bin/python3 -B - <<'PYLAB'
from os.path import lexists
from academy.native_course import AREAS
for path in AREAS.values():
    if lexists(path):
        raise SystemExit(f"Existing evidence location: {path}")
PYLAB
for unit in "${units[@]}"; do
    if systemctl cat "$unit" >/dev/null 2>&1; then
        echo "Existing service or mount: $unit" >&2
        exit 1
    fi
done
for user in academy-web academy-learner academy-validator; do
    if getent passwd "$user" >/dev/null || getent group "$user" >/dev/null; then
        echo "Existing installation identity: $user" >&2
        exit 1
    fi
done
for group in academy-content academy-evidence; do
    if getent group "$group" >/dev/null; then
        echo "Existing installation group: $group" >&2
        exit 1
    fi
done

if [[ ! -c /dev/loop-control ]]; then
    modprobe loop
    udevadm settle
fi
[[ -c /dev/loop-control ]] || { echo "A loop device controller is required." >&2; exit 1; }

(cd deploy && ./web-runtime.sh install)
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin academy-web
useradd --system --user-group --no-create-home --home-dir /srv/academy/home --shell /usr/sbin/nologin academy-learner
install -d -m 0755 /opt/linux-academy/academy/static/assets /srv/academy
install -d -m 0700 /etc/linux-academy /var/lib/linux-academy-storage
install -m 0755 deploy/web-runtime.sh /opt/linux-academy/
install -m 0644 deploy/web-requirements.lock /opt/linux-academy/
install -m 0644 academy/*.py /opt/linux-academy/academy/
install -m 0644 academy/static/*.html /opt/linux-academy/academy/static/
install -m 0644 academy/static/assets/* /opt/linux-academy/academy/static/assets/
umask 077
{
    printf 'ACADEMY_MODE=%s\n' "$mode"
    if [[ $mode != http ]]; then
        printf 'ACADEMY_ORIGIN=%s\nACADEMY_BIND=%s\n' "$origin" "$bind"
    fi
} > /etc/linux-academy/web.conf
if [[ $mode == proxy ]]; then
    printf 'ACADEMY_TRUSTED_PROXY=%s\n' "$proxy" >> /etc/linux-academy/web.conf
elif [[ $mode == direct ]]; then
    install -m 0600 -- "$certificate" /etc/linux-academy/tls.crt
    install -m 0600 -- "$private_key" /etc/linux-academy/tls.key
    install -d -m 0755 /etc/systemd/system/linux-academy-web.service.d
    install -m 0644 deploy/direct-tls.conf /etc/systemd/system/linux-academy-web.service.d/
fi
fallocate -l 1G /var/lib/linux-academy-storage/home.ext4
mkfs.ext4 -q /var/lib/linux-academy-storage/home.ext4

for unit in "${units[@]}"; do
    install -m 0644 "deploy/$unit" /etc/systemd/system/
done
systemctl daemon-reload
systemctl start srv-academy.mount
install -d -m 0700 -o academy-learner -g academy-learner /srv/academy/home
install -m 0600 -o academy-learner -g academy-learner /etc/skel/.bashrc /srv/academy/home/.bashrc
(cd /opt/linux-academy && /usr/bin/python3 -B -m academy.auth --setup /etc/linux-academy/verifier) > /etc/linux-academy/setup-key
./deploy/install-course.sh
if [[ $mode == http ]]; then
    /usr/bin/python3 -B -m academy.config --http-access /etc/linux-academy/setup-key
else
    printf '\nPrivate first-run setup link\n%s/#setup=%s\n\n' "$origin" "$(< /etc/linux-academy/setup-key)"
fi
echo "Services are staged. Start linux-academy-web.service for the deployment acceptance checks."
