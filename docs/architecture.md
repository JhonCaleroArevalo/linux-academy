# Architecture

Academy runs as three systemd services. The aiohttp web service handles the
single web account, browser API and WebSocket. It requests Bash and exercise
validation through separate activation sockets owned by the web identity.
The Bash broker checks the peer UID, starts a real PTY as the learner UID
and relays bounded binary frames. The validator checks the same peer UID
and validates declared activity outputs inside the work volume. Both workers
run with limited capabilities, namespaces and resource budgets.

The application stores user and progression state in SQLite outside the
learner's mounts. The curriculum pins IDs, progression order, evidence and
accepted outputs. For timed assessment the server owns the deadline,
difficulty and scoring. The validator captures submitted evidence separately
from the writable work path. Recoverable captures and settlements use
persistent receipts and transaction boundaries. Rapid Fire keeps its bank
server-side and includes explanations after settlement.

The default browser endpoint serves direct IPv4 HTTP on TCP 8765.
It verifies Host against the destination address of the accepted
connection and applies the corresponding Origin check. The browser
opens a same-origin WebSocket. Direct TLS and trusted reverse-proxy
HTTPS are available for encrypted browser access.

The public Debian application and catalog packages make up one installation.
The portable installation carries equivalent runtime and curriculum in one
archive. Both use the same root-owned evidence layout, protected account
state and bounded ext4 work volume. The browser has locally bundled assets.
See [installation](../INSTALL.md), [security](../SECURITY.md) and
[distribution](../DISTRIBUTION.md).
