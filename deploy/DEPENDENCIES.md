# Dependency inventory

The Debian runtime and portable format target Debian 13 amd64 and use
CPython 3.13. The system packages in `debian13-packages.txt` provide
systemd, the Linux workspace, filesystem and package lifecycle tools, and
the commands used by the curriculum. Their exact installed versions depend
on the operator's Debian repositories. APT supplies their license files
under `/usr/share/doc/<package>/copyright`.

The web helper installs the following stable PyPI wheels into a
release-specific, root-owned environment. Their hashes are in
`web-requirements.lock`. Upstream distributions contain their own
license notices. Academy packages the lock and installer.

| Dependency | Version | License | Source |
| --- | --- | --- | --- |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | [aio-libs/aiohttp](https://github.com/aio-libs/aiohttp) |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | [aio-libs/aiohappyeyeballs](https://github.com/aio-libs/aiohappyeyeballs) |
| aiosignal | 1.4.0 | Apache-2.0 | [aio-libs/aiosignal](https://github.com/aio-libs/aiosignal) |
| attrs | 26.1.0 | MIT | [python-attrs/attrs](https://github.com/python-attrs/attrs) |
| frozenlist | 1.8.0 | Apache-2.0 | [aio-libs/frozenlist](https://github.com/aio-libs/frozenlist) |
| idna | 3.22 | BSD-3-Clause | [kjd/idna](https://github.com/kjd/idna) |
| multidict | 7.3.0 | Apache-2.0 | [aio-libs/multidict](https://github.com/aio-libs/multidict) |
| propcache | 0.5.4 | Apache-2.0 | [aio-libs/propcache](https://github.com/aio-libs/propcache) |
| yarl | 1.25.1 | Apache-2.0 | [aio-libs/yarl](https://github.com/aio-libs/yarl) |

As evaluated for RC7, the maintained aiohttp stream includes upstream fixes
for the WebSocket queue issue CVE-2026-128132, the Python parser issue
CVE-2025-53643 and client DNS cache issue CVE-2026-34513. The app also
disables WebSocket compression and limits attachments, packet size and
timeouts. The server uses a constrained, authenticated UNIX connection for
exercise validation, outside the client's HTTP DNS code path. Retest after
security updates. This version list is a build input, and later advisories
can change the support status. [Debian tracker](https://security-tracker.debian.org/tracker/source-package/python-aiohttp) · [Upstream changelog](https://docs.aiohttp.org/en/stable/changes.html)

See [third-party notices](THIRD_PARTY.md) for browser resources.
