"""
Tests BOTH the order-update and position-update feeds at once, so a
single real trade tells you the status of both. WITH the feed.consume()
fix applied to each. Run this the moment markets open tomorrow:

    python test_both_feeds_standalone.py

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

order_feed = GrowwFeed(groww)
position_feed = GrowwFeed(groww)

order_event_count = 0
position_event_count = 0
lock = threading.Lock()


def on_order_data(meta):
    global order_event_count
    with lock:
        order_event_count += 1
        n = order_event_count
    print(f"\n*** ORDER EVENT #{n} ***")
    print("meta:", meta)
    try:
        print("order update:", order_feed.get_fno_order_update())
    except Exception as e:
        print("error:", e)


def on_position_data(meta):
    global position_event_count
    with lock:
        position_event_count += 1
        n = position_event_count
    print(f"\n*** POSITION EVENT #{n} ***")
    print("meta:", meta)
    try:
        print("position update:", position_feed.get_fno_position_update())
    except Exception as e:
        print("error:", e)


def run_order_feed():
    order_feed.subscribe_fno_order_updates(on_data_received=on_order_data)
    order_feed.consume()


def run_position_feed():
    position_feed.subscribe_fno_position_updates(on_data_received=on_position_data)
    position_feed.consume()


threading.Thread(target=run_order_feed, daemon=True).start()
threading.Thread(target=run_position_feed, daemon=True).start()

print(f"\nBoth feeds subscribed. Waiting up to {TIMEOUT_SECONDS}s -- place ONE real trade on A1 now.\n")

start = time.time()
while time.time() - start < TIMEOUT_SECONDS:
    time.sleep(1)
    with lock:
        if order_event_count > 0 and position_event_count > 0:
            break

print("\n" + "=" * 50)
print(f"Order-update feed:    {'PASS' if order_event_count > 0 else 'FAIL'} ({order_event_count} event(s))")
print(f"Position-update feed: {'PASS' if position_event_count > 0 else 'FAIL'} ({position_event_count} event(s))")
print("=" * 50)
