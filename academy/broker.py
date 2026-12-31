"""Run one Bash PTY for one authenticated web connection."""

import asyncio
import errno
import fcntl
import os
import pty
import pwd
import signal
import socket
import struct
import termios

FRAME_LIMIT = 4096


def peer_uid(sock):
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", credentials)[1]


async def ready(fd, readable):
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def wake():
        if not future.done():
            future.set_result(None)

    register = loop.add_reader if readable else loop.add_writer
    unregister = loop.remove_reader if readable else loop.remove_writer
    register(fd, wake)
    try:
        await future
    finally:
        unregister(fd)


async def terminal_output(fd, writer):
    while True:
        await ready(fd, readable=True)
        try:
            data = os.read(fd, 16384)
        except BlockingIOError:
            continue
        except OSError as error:
            if error.errno == errno.EIO:
                return
            raise
        if not data:
            return
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout=10)


async def terminal_input(fd, reader):
    while True:
        size, = struct.unpack("!H", await reader.readexactly(2))
        if not 1 <= size <= FRAME_LIMIT:
            return
        frame = await asyncio.wait_for(reader.readexactly(size), timeout=5)
        if frame[0] == 1 and len(frame) == 5:
            rows, cols = struct.unpack("!HH", frame[1:])
            if not 2 <= rows <= 300 or not 2 <= cols <= 500:
                return
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        elif frame[0] == 0:
            data = memoryview(frame)[1:]
            while data:
                try:
                    data = data[os.write(fd, data):]
                except BlockingIOError:
                    await asyncio.wait_for(ready(fd, readable=False), timeout=5)
        else:
            return


async def relay(fd, sock):
    reader, writer = await asyncio.open_connection(sock=sock)
    tasks = [
        asyncio.create_task(terminal_input(fd, reader)),
        asyncio.create_task(terminal_output(fd, writer)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()


def run(sock, home, web_uid):
    if peer_uid(sock) != web_uid:
        raise PermissionError("Unexpected terminal peer")
    pid, fd = pty.fork()
    if pid == 0:
        try:
            sock.close()
            os.chdir(home)
            os.execve("/bin/bash", ["bash", "-i"], {
                "HOME": home, "PATH": "/usr/bin:/bin", "TERM": "xterm-256color",
                "LANG": "C.UTF-8", "HISTFILE": "/dev/null",
                "USER": pwd.getpwuid(os.getuid()).pw_name,
                "SHELL": "/bin/bash", "TMPDIR": "/tmp",
            })
        finally:
            os._exit(127)
    os.set_blocking(fd, False)
    try:
        asyncio.run(relay(fd, sock))
    finally:
        os.close(fd)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)


if __name__ == "__main__":
    learner = pwd.getpwnam("academy-learner")
    web = pwd.getpwnam("academy-web")
    if os.geteuid() != learner.pw_uid:
        raise SystemExit("The broker must run as academy-learner.")
    # Duplicate stdin so pty.fork can replace descriptors 0, 1 and 2 safely.
    run(socket.socket(fileno=os.dup(0)), learner.pw_dir, web.pw_uid)
