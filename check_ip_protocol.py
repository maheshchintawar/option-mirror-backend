"""
Checks which protocol Python itself will actually use to reach Groww --
not a generic curl test, but the real behavior your app's own
connections would follow.

    python check_ip_protocol.py
"""

import socket

print("=== What Python's DNS resolution returns for groww.in ===")
try:
    results = socket.getaddrinfo("groww.in", 443)
    for family, socktype, proto, canonname, sockaddr in results:
        proto_name = "IPv6" if family == socket.AF_INET6 else "IPv4" if family == socket.AF_INET else str(family)
        print(f"  {proto_name}: {sockaddr[0]}")
except Exception as e:
    print(f"  Failed: {e}")

print("\n=== Which one Python actually connects with by default ===")
try:
    with socket.create_connection(("groww.in", 443), timeout=5) as s:
        family_name = "IPv6" if s.family == socket.AF_INET6 else "IPv4" if s.family == socket.AF_INET else str(s.family)
        print(f"  Connected via: {family_name}")
        print(f"  Local address used: {s.getsockname()[0]}")
        print(f"  Remote address: {s.getpeername()[0]}")
except Exception as e:
    print(f"  Failed: {e}")

print("\n=== Forcing IPv4-only (same call, restricted to AF_INET) ===")
try:
    results_v4 = socket.getaddrinfo("groww.in", 443, socket.AF_INET)
    sockaddr = results_v4[0][4]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(5)
        s.connect(sockaddr)
        print(f"  Connected via IPv4, local address used: {s.getsockname()[0]}")
except Exception as e:
    print(f"  Failed: {e}")
