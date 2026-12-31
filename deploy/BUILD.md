# Build Linux Academy

Use the corresponding public source on Debian 13 amd64. Python 3.13,
dpkg-deb, GNU tar, gzip and xz are required. The runtime resolves a
hash-locked Python environment at setup. Building the artifacts uses no
network and does not rebuild the bundled third-party browser binaries.

```sh
python3 -B deploy/build-deb.py build --output dist
bash deploy/package.sh
```

The builder checks all certified curriculum inputs and assembles the same
catalog in both formats. The Debian builder emits an amd64 runtime, an
architecture-independent catalog, editable staging archives, inventory
files and checksums. Build from a controlled snapshot with the same
toolchain, epoch and maintainer value to compare bytes. The default Debian maintainer is Jacnix <jacnixlat@outlook.com>.
Set `ACADEMY_DEB_MAINTAINER` for builds that require a different
maintainer value.

To inspect the stage, use `build-deb.py prepare --staging /path/to/stage`,
then `build-deb.py package --staging /path/to/stage --output dist`.
Staging verification compares paths, bytes and modes and rejects unexpected
entries. The portable allowlist is in `deploy/package-files.txt`.
An editable archive includes instructions for reproducing its binary
with `dpkg-deb`. The complete public source includes the original curriculum
and certification inputs needed to regenerate the stage. The older versioned
course manifests are inputs to the current catalog and progress migrations.

To produce the complete source archive from the repository root, use the
release epoch in `deploy/releases.json` and normalize file order, ownership
and timestamps. The export uses the same allowlist when run from the
public repository.

```sh
version=$(python3 -c 'import json; print(json.load(open("deploy/releases.json"))["application_version"])')
epoch=$(python3 -c 'import json; print(json.load(open("deploy/releases.json"))["source_date_epoch"])')
work=$(mktemp -d)
umask 022
mkdir -p dist
python3 -B deploy/export-source.py "$work/linux-academy-$version"
tar -C "$work" --sort=name --mtime="@$epoch" --owner=0 --group=0 --numeric-owner \
    -cf "$work/source.tar" "linux-academy-$version"
gzip -n < "$work/source.tar" > "dist/linux-academy-$version-source.tar.gz"
rm -r -- "$work"
```

## Tests

Run the tests from the repository root with Nginx and OpenSSL available.

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes --only-binary=:all: -r deploy/web-requirements.lock
.venv/bin/python -B -m unittest discover -s tests -v
```

For browser regression checks, install Playwright and Pillow in the test
environment and install both Debian Chromium and the Chromium build
managed by Playwright. Set `ACADEMY_BROWSER_TEST=1` when running the suite.

Run the privileged native profiles on a Debian Academy guest with the
installed learner and validator identities. Generate a complete catalog
with `python3 -B deploy/catalog-build.py`. Use the installed Academy
Python interpreter under `/var/lib/linux-academy-python/` for the runner
because the profile imports the locked web dependencies. Run as root with
`curriculum-audit/run_native_profile.py --timed --catalog CATALOG OUTPUT`.
Run the same utility with only a separate `OUTPUT` argument for the
pedagogical profile. Each invocation requires a new output path. The
native profiles run the reference solutions, validators and restoration
checks in temporary directories. After installation, run
`tests/verify_deployment.py` with the runtime's Python interpreter,
the HTTPS origin, the trusted certificate and the learner username.
Use `--help` for the exact arguments.

## Updating the web dependency lock

Review the [Debian Security Tracker](https://security-tracker.debian.org/tracker/source-package/python-aiohttp)
and upstream advisories. Resolve the supported stable web framework and
its complete dependency set for Debian 13 amd64 and CPython 3.13 in a
disposable virtual environment. Record exact wheel hashes in
`web-requirements.lock`, update the dependency inventory, and run
application tests, actual HTTPS and WebSocket checks before packaging.
Publish updated packages and the portable archive. Debian and portable
installers use that release's lock. Multiple installed lock directories
allow a package rollback without changing the system Python.

For offline installation, download matching wheels on a trusted Debian
13 amd64 system using pip in a virtual environment with
`download --require-hashes --only-binary=:all: -r deploy/web-requirements.lock`.
Transfer the downloaded files privately and retain the original hash
lock. Check [third-party notices](THIRD_PARTY.md) before distribution.
