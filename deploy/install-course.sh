#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
for group in academy-content academy-evidence; do
    if ! getent group "$group" >/dev/null; then
        groupadd --system "$group"
    fi
done
if ! getent passwd academy-validator >/dev/null; then
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin academy-validator
fi
mountpoint -q /srv/academy
[[ $# -eq 0 || ( $# -eq 1 && $1 == --migration ) ]]
install -d -m 0750 -g academy-content /opt/linux-academy/course
for version in v1 v2 v3 v4 v5 v6 v7; do
    install -d -m 0750 -g academy-content "/opt/linux-academy/course/$version"
    install -m 0640 -g academy-content "course/$version/manifest.json" "/opt/linux-academy/course/$version/"
done
install -m 0640 -g academy-content course/v7/native.json course/v7/pipelines.json course/v7/assessment.json /opt/linux-academy/course/v7/
if [[ -f course/v7/pedagogy.json ]]; then
    /usr/bin/python3 -B -m academy.pedagogy course/v7/manifest.json
    install -m 0640 -g academy-content course/v7/pedagogy.json /opt/linux-academy/course/v7/
fi
if [[ -f course/catalog.json ]]; then
    install -m 0640 -g academy-content course/catalog.json /opt/linux-academy/course/catalog.json
fi
if [[ -d academy/rapid_fire_bank ]]; then
    install -d -m 0750 -g academy-content /opt/linux-academy/academy/rapid_fire_bank
    install -m 0640 -g academy-content academy/rapid_fire_bank/*.json /opt/linux-academy/academy/rapid_fire_bank/
fi
install -m 0644 academy/*.py /opt/linux-academy/academy/
for module in auth catalog course course_web native_course pedagogy pipelines resources validator web; do
    install -m 0640 -g academy-content "academy/$module.py" /opt/linux-academy/academy/
done
install -m 0644 academy/static/*.html /opt/linux-academy/academy/static/
install -m 0644 academy/static/assets/* /opt/linux-academy/academy/static/assets/
(cd /opt/linux-academy && /usr/bin/python3 -B -m academy.resources install "$@")
for unit in linux-academy-web.service linux-academy-pty@.service linux-academy-validator.socket linux-academy-validator@.service; do
    install -m 0644 "deploy/$unit" /etc/systemd/system/
done
install -m 0755 deploy/web-runtime.sh /opt/linux-academy/
install -m 0644 deploy/web-requirements.lock /opt/linux-academy/
systemctl daemon-reload
