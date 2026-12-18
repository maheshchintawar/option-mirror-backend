"""
Lists EVERY public method on GrowwAPI (not filtered by keyword this
time), to check for any historical-data endpoint we might have missed
by only searching for 'order'/'trade'/'pnl' earlier -- things like a
statement, ledger, report, or history export could be named differently.

    python check_all_groww_methods.py
"""

import inspect

from growwapi import GrowwAPI

print("ALL public methods and constants on GrowwAPI:\n")
for name in sorted(dir(GrowwAPI)):
    if name.startswith("_"):
        continue
    attr = getattr(GrowwAPI, name)
    if callable(attr):
        try:
            sig = inspect.signature(attr)
            print(f"METHOD  {name}{sig}")
        except (ValueError, TypeError):
            print(f"METHOD  {name}(...)")
    else:
        print(f"CONST   {name} = {attr!r}")

print("\n" + "=" * 60)
print("Full docstrings for anything with 'history', 'report', 'statement', 'ledger', 'export', 'download', 'day', 'date' in the name:")
print("=" * 60)
for name in sorted(dir(GrowwAPI)):
    if name.startswith("_"):
        continue
    lower = name.lower()
    if any(kw in lower for kw in ["history", "report", "statement", "ledger", "export", "download", "day", "date"]):
        attr = getattr(GrowwAPI, name)
        print(f"\n{name}")
        if callable(attr) and attr.__doc__:
            print(attr.__doc__.strip())
