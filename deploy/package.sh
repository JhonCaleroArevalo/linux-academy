#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
mkdir -p dist
version=$(/usr/bin/python3 -B -c 'import json; print(json.load(open("deploy/releases.json"))["application_version"])')
name=linux-academy-$version-portable.tar.gz
epoch=${SOURCE_DATE_EPOCH:-$(/usr/bin/python3 -B -c 'import json; print(json.load(open("deploy/releases.json"))["source_date_epoch"])')}
staging=$(mktemp -d -- dist/.release.XXXXXXXX)
trap 'rm -r -- "$staging"' EXIT
/usr/bin/python3 -B deploy/release_check.py "$PWD"
PYTHONPATH=. /usr/bin/python3 -B curriculum-audit/report.py \
    --execution curriculum-audit/execution.json --require-complete --no-write
mkdir "$staging/course"
/usr/bin/python3 -B deploy/catalog-build.py > "$staging/course/catalog.json"
tar --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner \
    --no-recursion --verbatim-files-from --transform='s,^,linux-academy/,' \
    --create --file=- --files-from=deploy/package-files.txt -C "$staging" course/catalog.json |
    gzip -n > "$staging/$name"
(cd "$staging" && sha256sum "$name" > "$name.sha256")
mv -f -- "$staging/$name" "$staging/$name.sha256" dist/
echo "Built dist/$name and dist/$name.sha256."
