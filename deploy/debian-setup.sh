#!/bin/bash
set -euo pipefail
umask 077

runtime=/usr/lib/linux-academy
config=/etc/linux-academy
storage=/var/lib/linux-academy-storage
unit_dir=/etc/systemd/system
web=linux-academy-web.service
cd "$runtime"
[[ $EUID == 0 ]] || { echo "Run linux-academy-setup as root." >&2; exit 1; }

release=$(dpkg-query -W -f='${db:Status-Status}' linux-academy)
[[ $release == installed ]] || { echo "Install and configure the Debian package first." >&2; exit 1; }

if [[ ${1:-} == --web-runtime && $# -le 2 ]]; then
    ./web-runtime.sh install "${@:2}"
    if [[ -f $config/.debian-configured ]]; then
        systemctl start "$web"
    fi
    exit 0
fi

if [[ -f $config/.debian-configured && $# == 0 ]]; then
    ./web-runtime.sh install
    "$runtime/lifecycle" install-existing
    systemctl enable --now "$web"
    /usr/bin/python3 -B -m academy.distribution_admin wait linux-academy
    exit
fi

mode=proxy
if [[ $# == 0 ]]; then
    mode=http
elif [[ ${1:-} == --direct && $# == 5 ]]; then
    mode=direct
    shift
    /usr/bin/python3 -B - "$3" "$4" <<'PY'
import ssl
import sys

ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(sys.argv[1], sys.argv[2])
PY
    arguments=2
elif [[ $# == 3 ]]; then
    arguments=3
else
    echo "Usage: linux-academy-setup" >&2
    echo "       linux-academy-setup HTTPS_ORIGIN BIND_IP TRUSTED_PROXY_IP" >&2
    echo "       linux-academy-setup --direct HTTPS_ORIGIN BIND_IP CERT KEY" >&2
    echo "       linux-academy-setup --web-runtime [WHEEL_DIRECTORY]" >&2
    exit 2
fi
[[ ! -e /opt/linux-academy && ! -e $config/.debian-configured ]] ||
    { echo "Academy already has a configuration or a portable runtime." >&2; exit 1; }
if [[ $mode != http ]]; then
    configuration=$(/usr/bin/python3 -B -m academy.config "${@:1:arguments}")
    read -r origin bind proxy <<< "$configuration"
fi
. /etc/os-release
[[ $ID == debian && $VERSION_ID == 13 && -r /sys/fs/cgroup/cgroup.controllers ]] ||
    { echo "A Debian 13 systemd installation with cgroup v2 is required." >&2; exit 1; }

install -d -o root -g root -m 0755 /run/linux-academy-locks
exec 8>/run/linux-academy-locks/setup.lock
flock 8
[[ ! -e $config/.debian-configured && ! -e /var/lib/linux-academy/academy.sqlite ]] ||
    { echo "Existing Academy data requires reinstatement or portable adoption." >&2; exit 1; }

./web-runtime.sh install
"$runtime/lifecycle" accounts
install -d -m 0700 "$config" "$storage"
install -d -m 0755 /srv/academy
if [[ ! -c /dev/loop-control ]]; then
    modprobe loop
    udevadm settle
fi
[[ -c /dev/loop-control ]] || { echo "A loop device controller is required." >&2; exit 1; }
if [[ ! -f $storage/home.ext4 ]]; then
    staged=$(mktemp "$storage/.home.XXXXXXXX")
    trap 'rm -f -- "$staged"' EXIT
    fallocate -l 1G "$staged"
    mkfs.ext4 -q "$staged"
    mv -T -- "$staged" "$storage/home.ext4"
    trap - EXIT
fi

systemctl start srv-academy.mount
mountpoint -q /srv/academy
install -d -m 0700 -o academy-learner -g academy-learner /srv/academy/home
if [[ ! -e /srv/academy/home/.bashrc && ! -L /srv/academy/home/.bashrc ]]; then
    install -m 0600 -o academy-learner -g academy-learner /etc/skel/.bashrc /srv/academy/home/.bashrc
fi
if [[ ! -e $config/verifier ]]; then
    [[ ! -e /var/lib/linux-academy/academy.sqlite ]] ||
        { echo "Restore the existing web verifier before configuring Academy." >&2; exit 1; }
    /usr/bin/python3 -B -m academy.auth --setup "$config/verifier" > "$config/setup-key"
fi
{
    printf 'ACADEMY_MODE=%s\n' "$mode"
    if [[ $mode != http ]]; then
        printf 'ACADEMY_ORIGIN=%s\nACADEMY_BIND=%s\n' "$origin" "$bind"
    fi
    if [[ $mode == proxy ]]; then
        printf 'ACADEMY_TRUSTED_PROXY=%s\n' "$proxy"
    fi
} > "$config/web.conf.new"
if [[ $mode == direct ]]; then
    install -m 0600 -- "$3" "$config/tls.crt"
    install -m 0600 -- "$4" "$config/tls.key"
    install -d -m 0755 "$unit_dir/$web.d"
    install -m 0644 "$runtime/direct-tls.conf" "$unit_dir/$web.d/direct-tls.conf"
fi
mv -T -- "$config/web.conf.new" "$config/web.conf"
"$runtime/lifecycle" install-existing
install -m 0600 /dev/null "$config/.debian-configured"
systemctl daemon-reload
systemctl enable --now "$web"
/usr/bin/python3 -B -m academy.distribution_admin wait linux-academy
if [[ $mode == http ]]; then
    /usr/bin/python3 -B -m academy.config --http-access "$config/setup-key"
elif [[ -s $config/setup-key ]]; then
    printf '\nPrivate first-run setup link\n%s/#setup=%s\n\n' "$origin" "$(<"$config/setup-key")"
fi
