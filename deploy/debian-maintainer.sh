#!/bin/bash
set -eu
package='@PACKAGE@'
action='@ACTION@'
runtime=/usr/lib/linux-academy
manifest="/usr/share/linux-academy/content/$package/curriculum.json"
maintenance="/run/linux-academy-maintenance"
barrier="$maintenance/$package"

guard_attempts() {
    [ -f /etc/linux-academy/.debian-configured ] || return 0
    install -d -m 0755 "$maintenance"
    touch "$barrier"
    if ! python3 -B - <<'PY'
import sqlite3
from pathlib import Path

database = Path("/var/lib/linux-academy/academy.sqlite")
if database.is_file():
    with sqlite3.connect(database, timeout=10) as db:
        db.execute("BEGIN IMMEDIATE")
        table = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ranked_attempt'").fetchone()
        pending = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ranked_submission'").fetchone()
        receipt = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'ranked_receipt'").fetchone()
        if (table and db.execute("SELECT 1 FROM ranked_attempt WHERE result IS NULL").fetchone()
                or pending and db.execute("SELECT 1 FROM ranked_submission").fetchone()
                or receipt and db.execute("SELECT 1 FROM ranked_receipt").fetchone()):
            raise SystemExit("Finish active timed attempts and pending captures before changing Academy packages.")
PY
    then
        rm -f -- "$barrier"
        return 1
    fi
}

case "$action:${1:-}" in
  preinst:install|preinst:upgrade)
    discard_failed_stage() {
        status=$?
        if [[ $status != 0 ]]; then rm -f -- "$barrier"; fi
        if [[ -n ${temporary:-} ]]; then rm -f -- "$temporary"; fi
    }
    trap discard_failed_stage EXIT
    guard_attempts
    if [ -f "/var/lib/linux-academy-content/$package.ready" ] &&
       [ ! -f "/var/lib/linux-academy-content/$package.previous.json" ]; then
      state=/var/lib/linux-academy-content
      temporary=$(mktemp "$state/.previous.XXXXXXXX")
      install -m 0600 "$manifest" "$temporary"
      mv -T -- "$temporary" "$state/$package.previous.json"
    fi
    ;;
  postinst:configure)
    if [ "$package" = linux-academy ]; then
      "$runtime/lifecycle" accounts
      for module in auth career catalog config course course_web distribution distribution_admin migrations native_course pedagogy pipelines progress_report ranked_analytics ranked_rules ranked_state ranking rapid_fire resource_updates resources reward_catalog rewards validator web; do
        chgrp academy-content "$runtime/academy/$module.py"
      done
      chgrp academy-content "$runtime/academy/rapid_fire_bank"
      chmod 0750 "$runtime/academy/rapid_fire_bank"
      chgrp academy-content "$runtime/academy/rapid_fire_bank/"*.json
      shared_manifest="/usr/share/linux-academy/content/linux-academy-catalog/curriculum.json"
      if [ -f "$shared_manifest" ]; then
        chgrp academy-content "$shared_manifest"
        if [ -d "$(dirname "$shared_manifest")/validation" ]; then
          chgrp -R academy-content "$(dirname "$shared_manifest")/validation"
        fi
      fi
      systemctl daemon-reload
    fi
    if getent group academy-content >/dev/null; then
      chgrp academy-content "$manifest"
      if [ -d "$(dirname "$manifest")/validation" ]; then
        chgrp -R academy-content "$(dirname "$manifest")/validation"
      fi
    fi
    if [ "$package" = linux-academy-catalog ] &&
       ! grep -qs '"layout":"unified"' "/usr/share/linux-academy/content/linux-academy/curriculum.json"; then
      rm -f -- "$barrier"
      exit 0
    fi
    if [ -f /etc/linux-academy/.debian-configured ] && [ -x "$runtime/lifecycle" ]; then
      "$runtime/lifecycle" install "$package"
      if [ "$package" = linux-academy ]; then
        if (cd "$runtime" && ./web-runtime.sh check); then
          deb-systemd-invoke start linux-academy-web.service
        else
          echo "Run linux-academy-setup --web-runtime to install the updated web dependency lock." >&2
        fi
      fi
    fi
    rm -f -- "$barrier"
    ;;
  prerm:remove|prerm:deconfigure)
    if [ -f /etc/linux-academy/.debian-configured ]; then
      guard_attempts
      if [ "$package" = linux-academy ]; then
        deb-systemd-invoke stop linux-academy-web.service linux-academy-pty.socket linux-academy-validator.socket
      fi
      if [ -x "$runtime/lifecycle" ]; then
        # APT removes reverse dependencies first. Keep the catalog
        # provisioner available while its actual managed originals go away.
        "$runtime/lifecycle" remove linux-academy-catalog
      fi
      if [ "$package" = linux-academy ]; then
        deb-systemd-invoke stop srv-academy.mount
        systemctl disable linux-academy-web.service
      fi
    fi
    ;;
  prerm:upgrade)
    guard_attempts
    if [ "$package" = linux-academy ] && [ -f /etc/linux-academy/.debian-configured ]; then
      deb-systemd-invoke stop linux-academy-web.service linux-academy-pty.socket linux-academy-validator.socket
    fi
    ;;
  postrm:remove|postrm:purge)
    if [ "$package" = linux-academy ]; then
      systemctl daemon-reload
    fi
    rm -f -- "$barrier"
    ;;
  postrm:abort-install|postrm:abort-upgrade)
    rm -f -- "$barrier"
    ;;
esac
