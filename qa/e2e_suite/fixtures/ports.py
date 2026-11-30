"""Ephemeral loopback port allocation and readiness utilities."""

from __future__ import annotations

import socket
import time


def pick_free_port(host: str = "127.0.0.1") -> int:
    """Bind an ephemeral TCP socket to (host, 0) and return its port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def pick_free_ports(count: int, host: str = "127.0.0.1") -> list[int]:
    """Allocate ``count`` distinct ephemeral TCP ports simultaneously."""
    if count < 0:
        raise ValueError(f"count must be >= 0, got {count}")
    if count == 0:
        return []
    sockets: list[socket.socket] = []
    ports: list[int] = []
    try:
        for _ in range(count):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind((host, 0))
            sockets.append(sock)
            ports.append(int(sock.getsockname()[1]))
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
    return ports


def wait_port_open(host: str, port: int, timeout: float = 30.0, interval: float = 0.1) -> None:
    """Wait until TCP connect to (host, port) succeeds or raise TimeoutError."""
    deadline = time.monotonic() + timeout
    last_err: OSError | None = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=min(1.0, max(0.05, deadline - time.monotonic()))):
                return
        except OSError as exc:
            last_err = exc
            time.sleep(interval)
    raise TimeoutError(f"Port {host}:{port} did not open within {timeout:.1f}s ({last_err})")


def is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    """Return True if a TCP connection to (host, port) succeeds."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


__all__ = ["is_port_open", "pick_free_port", "pick_free_ports", "wait_port_open"]
