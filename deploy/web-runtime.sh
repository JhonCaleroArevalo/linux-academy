#!/bin/bash
set -euo pipefail
# Run from the application root. The dependency lock selects an immutable environment.
root=/var/lib/linux-academy-python
lock=web-requirements.lock
digest=$(sha256sum "$lock")
environment=$root/${digest%% *}

case "${1:-}" in
    install)
        [[ $EUID == 0 ]] || { echo "Install the Academy web runtime as root." >&2; exit 1; }
        [[ $(dpkg --print-architecture) == amd64 ]] || { echo "The locked web runtime requires Debian 13 amd64." >&2; exit 1; }
        install -d -o root -g root -m 0755 "$root"
        exec 9>"$root/.install.lock"
        flock 9
        if cmp -s "$lock" "$environment/requirements.lock"; then
            exit 0
        fi
        [[ ! -e $environment && ! -L $environment ]]
        stage=$(mktemp -d "$root/.build.XXXXXXXX")
        trap 'rm -rf -- "$stage"' EXIT
        /usr/bin/python3 -I -m venv "$stage"
        options=(--index-url https://pypi.org/simple)
        if [[ $# == 2 ]]; then
            [[ -d $2 ]] || { echo "The offline wheel directory is missing." >&2; exit 1; }
            options=(--no-index --find-links "$2")
        fi
        PIP_CONFIG_FILE=/dev/null "$stage/bin/python" -I -m pip --isolated --disable-pip-version-check \
            install --no-cache-dir --only-binary=:all: --require-hashes "${options[@]}" -r "$lock"
        "$stage/bin/python" -I -m pip check
        install -m 0644 "$lock" "$stage/requirements.lock"
        # The package setup is deliberately the only writer. Services use python directly.
        chmod 0755 "$stage"
        chmod -R a+rX,go-w "$stage"
        mv -T -- "$stage" "$environment"
        ;;
    check|run)
        cmp -s "$lock" "$environment/requirements.lock" && [[ -x $environment/bin/python ]] ||
            { echo "Install the web dependency lock using the Academy setup procedure." >&2; exit 1; }
        if [[ $1 == run ]]; then
            exec "$environment/bin/python" -B -s -m academy.web
        fi
        ;;
    *)
        echo "Usage: web-runtime.sh install [WHEEL_DIRECTORY] | check | run" >&2
        exit 2
        ;;
esac
