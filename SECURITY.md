# Security policy

Report a suspected vulnerability privately using **Security → Advisories →
Report a vulnerability** in the official repository. If the form is unavailable, email
<jacnixlat@outlook.com> privately. Include the Academy
version, Debian version, affected component and enough detail for a safe
disposable reproduction. Omit real credentials, learner data and terminal
transcripts. The maintainer reviews severity and applicability privately,
coordinates a fix and credits reporters who consent. Public releases
support the latest Academy version on Debian 13 amd64.

## Deployment boundary

Run Academy in a dedicated guest. One installation provides one web
account, one persistent workspace and one attached terminal. The
installation administrator controls the guest and can modify the software
and local scores. Learners authenticate over HTTP or HTTPS and use a separate
unprivileged OS account inside systemd limits. Separate web and validator
identities control state and evidence. The learner shell has private
networking, devices and IPC, writable bounded work and scratch mounts,
and CPU, memory and task limits. Do not share installations among mutually
untrusted people.

The default listener serves direct IPv4 HTTP on TCP 8765. The server
checks Host against the destination address and checks Origin on
authenticated writes and terminal connections. HTTP uses a separate
host-only, HttpOnly, SameSite=Strict session cookie. HTTP does not encrypt
credentials, sessions, or terminal traffic. Restrict TCP 8765 to a trusted
network or select an HTTPS profile for untrusted networks.

For network HTTPS, require the exact configured origin. Use direct TLS or trust a single
operator-controlled proxy IP with the forwarding requirements in
[Installation](INSTALL.md). Restrict the backend listener to the proxy
with the guest firewall. Bound connection rates, request rates and timeouts
at ingress. Protect the operator's setup link, verifier and data backups.
Protect the host independently of the learner service's mount boundary.

## Updates

Install current Debian security updates. Academy pins the web application's
Python packages in a dedicated virtual environment. Update that lock
through a reviewed Academy release and follow the
[build and update procedure](deploy/BUILD.md). The environment lives outside
the writable Academy data and is independent of the system Python.
