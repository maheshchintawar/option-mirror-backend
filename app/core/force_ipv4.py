"""
Forces IPv4-only DNS resolution for the entire application.

WHY: confirmed via direct testing that this machine, having both IPv4
and IPv6 available, connects to groww.in via IPv6 by default -- using a
dynamic address Groww never whitelisted, instead of the static IPv4
that was specifically set up and whitelisted for this purpose. Every
library that resolves hostnames via the standard socket module
(requests, urllib3, and presumably growwapi's own REST + NATS feed
connections) is affected by this same default behavior.

HOW: monkey-patches socket.getaddrinfo to filter out AF_INET6 (IPv6)
results before anything else ever sees them -- so every library
downstream, without needing any changes of its own, only ever gets
IPv4 addresses to connect to.

MUST be called once, as early as possible at app startup, before any
network connections are made -- ideally the very first line of
app/main.py, ahead of any other imports that might open a connection.
"""

import socket

_original_getaddrinfo = socket.getaddrinfo


def _ipv4_only_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    results = _original_getaddrinfo(host, port, family, type, proto, flags)
    ipv4_only = [r for r in results if r[0] == socket.AF_INET]
    return ipv4_only if ipv4_only else results  # fall back to original if genuinely no IPv4 exists


def force_ipv4():
    socket.getaddrinfo = _ipv4_only_getaddrinfo
    # print(), not logger.info() -- this runs at the very top of main.py,
    # before setup_logging() has configured any handlers yet. A log call
    # here would be silently discarded (confirmed via testing), never
    # reaching either the console or the log file.
    print("Forcing IPv4-only DNS resolution for the whole app (IPv6 results filtered out)")
