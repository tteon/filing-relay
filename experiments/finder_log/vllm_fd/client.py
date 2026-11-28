"""Send a scoped, sealed JSON body directly to a Linux vLLM Rust frontend."""

from array import array
import fcntl
import os
import socket


SEALS = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL
MAX_BODY = 8 * 1024 * 1024


def sealed_body(body):
    if not 0 < len(body) <= MAX_BODY:
        raise ValueError("request body outside FD protocol bounds")
    fd = os.memfd_create("vllm-request", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        remaining = memoryview(body)
        while remaining:
            remaining = remaining[os.write(fd, remaining):]
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, SEALS)
    except BaseException:
        os.close(fd)
        raise
    return fd


def exchange(path, fds, *, version=b"\x01", deadline=120):
    ancillary = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", fds))] if fds else []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(deadline)
        stream.connect(os.fspath(path))
        if stream.sendmsg([version], ancillary) != len(version):
            raise OSError("incomplete FD request frame")
        stream.shutdown(socket.SHUT_WR)
        with stream.makefile("rb") as response:
            status = response.read(2)
            if len(status) != 2:
                raise OSError("incomplete FD response status")
            return int.from_bytes(status, "big"), response.read()


def post(path, body, deadline=120):
    fd = sealed_body(body)
    try:
        return exchange(path, [fd], deadline=deadline)
    finally:
        os.close(fd)
