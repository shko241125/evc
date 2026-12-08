"""Runs as the first process inside a fresh network namespace: bring loopback up, then exec the command.

The namespace has no route to anything, so tests can talk to 127.0.0.1 (many
suites start local servers) and to nothing else.
"""
import fcntl
import os
import socket
import struct
import sys

SIOCGIFFLAGS, SIOCSIFFLAGS, IFF_UP = 0x8913, 0x8914, 0x1


def lo_up():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ifr = struct.pack("16sH22s", b"lo", 0, b"")
        flags = struct.unpack("16sH22s", fcntl.ioctl(s, SIOCGIFFLAGS, ifr))[1]
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sH22s", b"lo", flags | IFF_UP, b""))
    finally:
        s.close()


if __name__ == "__main__":
    try:
        lo_up()
    except OSError:
        pass
    os.execvp(sys.argv[1], sys.argv[1:])
