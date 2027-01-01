# Debian application and curriculum packages

Install the matching amd64 application and architecture-independent
catalog with APT, then run `sudo linux-academy-setup` to start the
HTTP listener on TCP 8765. Direct HTTPS and a trusted TLS proxy are also available. See the
[installation guide](../INSTALL.md) for examples, requirements, upgrading
and removal. The installed manual is also at
`/usr/share/doc/linux-academy/installation-guide.md`.

The runtime remains stopped until configured. Settle active attempts before
changing either package. If package configuration is interrupted, resolve
the recorded cause, then run `sudo dpkg --configure -a`. Academy retains
the maintenance guard while post-install provisioning is incomplete so
exercise writes cannot use a partially provisioned catalog. Once package
configuration succeeds, verify that the configured browser endpoint and
validation work. Install an updated web lock with
`sudo linux-academy-setup --web-runtime` if requested.
