# Academy

Academy is a free, open-source, self-hosted training platform for Linux,
system administration and infrastructure. It is designed for learners
who already know basic Linux commands and want to practice using them in
real operational scenarios.

- Work through 435 required activities and 15 optional reviews in the
  fictional Infrastructure & Operations career at Jacnix Technologies.
- Use a real Bash terminal and a persistent workspace. Study theory, run
  guided examples and validate the results of your work.
- Track academic progress and take timed Ranked assessments with medals
  and optional Hardcore streaks. Review concepts with Rapid Fire quizzes
  and explanations after each round.

![Academy Workspace with the lesson and Bash terminal](docs/screenshots/workspace.png)

![Academy Learning Path with the opening career chapter](docs/screenshots/learning-path.png)

## Install

Use a dedicated Debian 13 amd64 guest with systemd, cgroup v2 and loop
devices. Allocate at least 2 vCPUs, 1.5 GiB of RAM and 8 GiB of disk.
Each instance has one web account and one persistent workspace. The
default setup prints an HTTP link at the server's IPv4 address on port 8765.

### Signed APT repository

On Debian 13 amd64, [download the Academy archive key](https://jhoncaleroarevalo.github.io/linux-academy/academy-archive-keyring.asc)
and check its fingerprint with `gpg --show-keys --with-fingerprint academy-archive-keyring.asc`.

```text
7B35 5343 98C2 D399 AAA7 74F2 95E5 93D4 6030 531E
```

From the download directory, add the key and repository once.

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

APT installs the catalog automatically. Open the private setup link shown
by the installer. Use the server's IPv4 address in your browser.
[Installation](INSTALL.md) covers network access and optional HTTPS.

### Direct downloads

[GitHub Releases](https://github.com/JhonCaleroArevalo/linux-academy/releases/latest) carries the
runtime and catalog packages, portable archive, matching source and
SHA-256 checksums. [Install and operate Academy](INSTALL.md) covers
verification, setup, updates and removal.

[Build and test](deploy/BUILD.md) · [Architecture](docs/architecture.md) ·
[Distribution](DISTRIBUTION.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md) · [Third-party notices](deploy/THIRD_PARTY.md)

**Creator & Maintainer**  
Jacnix · <jacnixlat@outlook.com>

Academy is licensed under [AGPL-3.0-only](LICENSE). Donations through
[Ko-fi](https://ko-fi.com/jacnix) are completely voluntary.
