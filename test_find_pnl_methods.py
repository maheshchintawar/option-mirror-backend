"""
Searches GrowwAPI's available methods for anything related to daily
P&L / trade book / holdings summary -- needed to fix a real gap: our
current P&L calculation only sees currently-OPEN positions, completely
missing realized P&L from anything already closed today.

    python test_find_pnl_methods.py
"""

from growwapi import GrowwAPI

print("All GrowwAPI methods containing 'pnl', 'trade', 'order', 'book', or 'summary':\n")
candidates = []
for name in dir(GrowwAPI):
    if name.startswith("_"):
        continue
    lower = name.lower()
    if any(kw in lower for kw in ["pnl", "trade", "order", "book", "summary", "history"]):
        candidates.append(name)

for name in sorted(candidates):
    print(f"  {name}")

print("\n" + "=" * 60)
print("For each candidate above that looks promising, check its signature:")
print("=" * 60)

import inspect

for name in sorted(candidates):
    try:
        sig = inspect.signature(getattr(GrowwAPI, name))
        print(f"\n{name}{sig}")
        doc = getattr(GrowwAPI, name).__doc__
        if doc:
            print(f"  docstring: {doc.strip()[:200]}")
    except Exception as e:
        print(f"\n{name}: couldn't inspect ({e})")
