"""
Standalone test for force_ipv4.py itself -- confirms the patch actually
changes Python's default connection behavior from IPv6 to IPv4, using
your real network. No venv or growwapi needed.

Run this from your backend/ folder (the same place you'd run uvicorn
from) -- it imports force_ipv4 the same way the real app does.

    python test_force_ipv4_standalone.py
"""

import socket
from app.core.force_ipv4 import force_ipv4

print("=== BEFORE force_ipv4(): default behavior ===")
with socket.create_connection(("groww.in", 443), timeout=5) as s:
    family_name = "IPv6" if s.family == socket.AF_INET6 else "IPv4"
    print(f"Connected via: {family_name}")
    print(f"Local address used: {s.getsockname()[0]}")

force_ipv4()

print("\n=== AFTER force_ipv4(): should now be IPv4 ===")
with socket.create_connection(("groww.in", 443), timeout=5) as s:
    family_name = "IPv6" if s.family == socket.AF_INET6 else "IPv4"
    print(f"Connected via: {family_name}")
    print(f"Local address used: {s.getsockname()[0]}")
    if family_name == "IPv4":
        print("\nPASS: force_ipv4() correctly switched the default connection to IPv4.")
    else:
        print("\nUNEXPECTED: still IPv6 after calling force_ipv4() -- something's off, worth investigating further.")
