"""Check the deployed learner boundary through the authenticated terminal."""

import argparse
import asyncio
import getpass
import shlex
import ssl

from aiohttp import ClientSession, CookieJar


CHECKS = """
import grp
import os
import pathlib
import pwd
import socket

assert os.geteuid() == pwd.getpwnam('academy-learner').pw_uid
status = pathlib.Path('/proc/self/status').read_text()
assert 'NoNewPrivs:\t1' in status
assert 'CapEff:\t0000000000000000' in status
assert set(os.getgroups()) <= {os.getgid(), grp.getgrnam('academy-evidence').gr_gid}
assert grp.getgrnam('academy-evidence').gr_gid in os.getgroups()
assert not os.access('/opt/linux-academy/academy/web.py', os.W_OK)
assert not os.access('/usr/lib/linux-academy/academy/web.py', os.W_OK)
assert not os.access('/usr/share/linux-academy/content/linux-academy/curriculum.json', os.R_OK)
assert not os.access('/usr/share/linux-academy/content/linux-academy-catalog/curriculum.json', os.R_OK)
assert not os.access('/etc/linux-academy/verifier', os.R_OK)
assert not os.access('/var/lib/linux-academy/academy.sqlite', os.R_OK)
assert not os.access('/run/linux-academy-pty.sock', os.W_OK)
assert not os.access('/run/linux-academy-validator.sock', os.W_OK)
assert not os.access('/usr/lib/linux-academy/academy/rapid_fire_bank/manifest.json', os.R_OK)
assert not os.access('/opt/linux-academy/academy/rapid_fire_bank/manifest.json', os.R_OK)
assert not os.access('/var/lib/linux-academy-validation', os.R_OK)
assert any(' /srv/academy ' in line and {'nodev', 'nosuid'} <= set(line.split()[5].split(','))
           for line in pathlib.Path('/proc/self/mountinfo').read_text().splitlines())
assert [name for _, name in socket.if_nameindex()] == ['lo']

cgroup_path = pathlib.Path('/proc/self/cgroup').read_text().strip().split(':', 2)[2]
cgroup = pathlib.Path('/sys/fs/cgroup' + cgroup_path)
assert int((cgroup / 'pids.max').read_text()) == 64
assert int((cgroup / 'memory.max').read_text()) == 384 * 1024**2
quota, period = map(int, (cgroup / 'cpu.max').read_text().split())
assert quota / period == 0.75
for path, limit in [('.', 1024), ('/tmp', 64), ('/var/tmp', 32), ('/dev/shm', 32)]:
    disk = os.statvfs(path)
    assert 0 < disk.f_blocks * disk.f_frsize <= limit * 1024**2, path
print('DEPLOYMENT_' + 'CHECKS_PASSED')
"""


async def verify(origin, certificate, password, username="learner"):
    tls = ssl.create_default_context(cafile=certificate)
    headers = {"Origin": origin}
    async with ClientSession(cookie_jar=CookieJar(unsafe=True)) as client:
        async with client.post(origin + "/login", data={"username": username, "password": password}, headers=headers,
                               ssl=tls, allow_redirects=False) as response:
            if response.status != 303:
                raise SystemExit(f"Sign-in failed with HTTP {response.status}.")
        try:
            async with client.ws_connect(origin + "/terminal", headers=headers, ssl=tls) as ws:
                command = "python3 -c " + shlex.quote("exec(" + repr(CHECKS) + ")")
                command += " || printf 'DEPLOYMENT_%s\\n' CHECKS_FAILED"
                await ws.send_bytes(b"\0" + command.encode() + b"\r")
                output = b""
                async with asyncio.timeout(10):
                    while b"\rDEPLOYMENT_CHECKS_PASSED\r\n" not in output:
                        output += await ws.receive_bytes()
                        if b"\rDEPLOYMENT_CHECKS_FAILED\r\n" in output or len(output) > 32768:
                            raise SystemExit(output.decode(errors="replace"))
                print("Passed learner identity, privilege, file-access, network and resource checks.")
        finally:
            async with client.post(origin + "/logout", headers=headers, ssl=tls):
                pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("origin")
    parser.add_argument("--certificate", help="CA or self-signed test certificate to trust")
    parser.add_argument("--username", default="learner", help="Web account username")
    args = parser.parse_args()
    asyncio.run(verify(args.origin, args.certificate, getpass.getpass("Installation password: "), args.username))
