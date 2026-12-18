"""
Standalone test of Groww's order-update feed, WITH the feed.consume()
fix applied. Run this the moment markets open tomorrow:

    python test_feed_standalone.py

It will:
  1. Connect and subscribe (you'll see "Ready to Groww!" from the SDK
     itself if the connection succeeds)
  2. Wait up to TIMEOUT_SECONDS for you to place a real trade on A1
  3. Print a clear PASS/FAIL summary and exit on its own -- no need to
     Ctrl+C or guess whether it worked

Fill in A1's real credentials below before running.
"""

import threading
import time

import pyotp
from growwapi import GrowwAPI, GrowwFeed

API_KEY = "PASTE_A1_TOTP_TOKEN_JWT_HERE"       # the long eyJ... value
TOTP_SECRET = "PASTE_A1_TOTP_SECRET_HERE"      # short base32 secret

TIMEOUT_SECONDS = 120  # place your test trade within this window

totp = pyotp.TOTP(TOTP_SECRET).now()
access_token = GrowwAPI.get_access_token(api_key=API_KEY, totp=totp)
groww = GrowwAPI(access_token)

feed = GrowwFeed(groww)

event_count = 0
events_lock = threading.Lock()


def on_data_received(meta):
    global event_count
    with events_lock:
        event_count += 1
        n = event_count
    print(f"\n*** EVENT #{n} RECEIVED ***")
    print("meta:", meta)
    try:
        update = feed.get_fno_order_update()
        print("order update:", update)
    except Exception as e:
        print("error fetching order update:", e)


def run_feed():
    feed.subscribe_fno_order_updates(on_data_received=on_data_received)
    feed.consume()


feed_thread = threading.Thread(target=run_feed, daemon=True)
feed_thread.start()

print(f"\nWaiting up to {TIMEOUT_SECONDS} seconds -- place a real trade on A1 now.\n")

start = time.time()
while time.time() - start < TIMEOUT_SECONDS:
    time.sleep(1)
    with events_lock:
        if event_count > 0:
            break

print("\n" + "=" * 50)
if event_count > 0:
    print(f"PASS: received {event_count} event(s). The push feed works.")
else:
    print("FAIL: no events received within the timeout.")
    print("If you definitely placed a trade during this window, the")
    print("push feed likely does not cover manually-placed orders after")
    print("all, and polling mode remains the right approach.")
print("=" * 50)
