# Install and operate Linux Academy

Use a dedicated Debian 13 amd64 guest with systemd, cgroup v2 and loop
devices. Allow at least 2 vCPU, 1.5 GiB RAM and 8 GiB disk, with extra
space for operator backups. The bounded learner image uses 1 GiB. Each
Academy installation supports one web account.

## Install from the signed APT repository

On Debian 13 amd64, install the tools for downloading and checking the
Academy archive key. Run these commands in your download directory.

```sh
sudo apt update
sudo apt install ca-certificates wget gpg
wget -O academy-archive-keyring.asc https://jhoncaleroarevalo.github.io/linux-academy/academy-archive-keyring.asc
gpg --show-keys --with-fingerprint academy-archive-keyring.asc
```

Confirm that the fingerprint matches
`7B35 5343 98C2 D399 AAA7 74F2 95E5 93D4 6030 531E` before continuing.

```sh
sudo install -d -m 0755 /etc/apt/keyrings
sudo install -m 0644 academy-archive-keyring.asc /etc/apt/keyrings/academy-archive-keyring.asc
sudo tee /etc/apt/sources.list.d/academy.sources >/dev/null <<'EOF'
Types: deb
URIs: https://jhoncaleroarevalo.github.io/linux-academy/
Suites: trixie
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/academy-archive-keyring.asc
EOF
sudo apt update
sudo apt install linux-academy
sudo linux-academy-setup
```

APT installs the catalog automatically. Continue to [First access](#first-access).

## Install from downloaded Debian packages

Download both packages and `SHA256SUMS` from the same [GitHub Release](https://github.com/JhonCaleroArevalo/linux-academy/releases/latest).
In the download directory, verify the files you downloaded. The
`--ignore-missing` option allows the manifest to list other release
assets. Check that both package filenames report `OK` before installation.

```sh
sha256sum --check --ignore-missing SHA256SUMS
```

Use a directory containing only the matching pair of Debian packages.

```sh
sudo apt install ./linux-academy_*_amd64.deb ./linux-academy-catalog_*_all.deb
sudo linux-academy-setup
```

## First access

Open the private HTTP setup link printed by the installer. Use the
server's IPv4 address when opening Academy from another computer, for
example `http://192.0.2.10:8765`. Use `http://localhost:8765` on the
server itself. Create your username and password, then sign in at the
same address. Keep the setup link private.

Allow TCP 8765 from your trusted network if the server has a firewall.
HTTP carries credentials, sessions and terminal traffic without
encryption. For access over an untrusted network, use
[direct HTTPS](#direct-https) or a [trusted reverse proxy](#reverse-proxy).

## Portable archive

Download the portable archive and `SHA256SUMS` from the same GitHub
Release. Run the checksum command above and confirm the archive reports
`OK`. Extract it and enter its `linux-academy` directory. Install the
Debian dependencies and set up Academy with the following commands.

```sh
xargs -r -a deploy/debian13-packages.txt sudo apt install
sudo bash deploy/install.sh
sudo systemctl enable --now linux-academy-web.service
```

Follow the [first-access steps](#first-access). Installers fetch a locked set of Python
wheels into a dedicated root-owned environment. For an offline Debian
installation, first use `sudo linux-academy-setup --web-runtime /path/to/wheels`
with the exact locked wheels. For portable, run `sudo ./web-runtime.sh install
/path/to/wheels` from the archive's `deploy/` directory before installation.
A matching environment is reused without downloading.

## Direct HTTPS

To expose Academy directly over HTTPS, configure the origin, guest bind
address and a trusted certificate and private key during setup.

```sh
sudo linux-academy-setup --direct https://academy.example.test 192.0.2.10 /path/to/cert.pem /path/to/key.pem
```

For portable, pass the same arguments to `sudo bash deploy/install.sh`.
The certificate must cover the browser origin and be trusted by the client.

## Reverse proxy

When terminating TLS on a reverse proxy, omit `--direct` and the TLS
paths. Pass the HTTPS origin, a concrete guest bind IP and the trusted
proxy IP as the three positional arguments to `linux-academy-setup`
(Debian) or `deploy/install.sh` (portable). The upstream listens on TCP 8080 and accepts only that trusted
peer. Restrict the listener at the guest firewall. Forward WebSocket
upgrade traffic. Preserve the original browser Origin and public Host.
Overwrite X-Forwarded-Proto with the actual frontend scheme. For example
in a dedicated Nginx location:

```nginx
proxy_set_header Host $http_host;
proxy_set_header Origin $http_origin;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Real-IP $remote_addr;
proxy_http_version 1.1;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection $connection_upgrade;
```

Define the standard `$connection_upgrade` map in the HTTP configuration.
Use proxy connection, request rate and timeout limits appropriate for
one learner. Only after the proxy overwrites X-Real-IP, set
`ACADEMY_PROXY_CLIENT_IP=1` in `/etc/linux-academy/web.conf` and restart the
web unit to distinguish clients for authentication cooldowns. Without
that option the backend uses the connected proxy address.

## Updates and removal

Settle pending timed attempts and validation captures before updating.
Back up matching state and work before replacing runtime and catalog.
For Debian, install the new pair. An upgrade uses the existing listener configuration. If the runtime lock changed, run
`sudo linux-academy-setup --web-runtime` and verify units and sign-in.
For portable, extract the new release, install any new Debian
dependencies, then run `sudo bash deploy/update.sh` from the extracted
tree. Use the same packaging format throughout an installation.

Remove Debian with `sudo apt remove linux-academy linux-academy-catalog`.
For portable run `sudo bash deploy/uninstall.sh --keep-data` from the matching
extracted release. Removal keeps operator configuration, learner data,
and the bounded work image for recovery. Preserve those directories before
reusing the guest. Review and remove retained state explicitly if you
want a blank installation. Use a pristine guest to begin fresh.

Inspect `systemctl status linux-academy-web.service` and
`journalctl -u linux-academy-web.service` to diagnose failure. See the
[security policy](SECURITY.md) and [build guide](deploy/BUILD.md).
