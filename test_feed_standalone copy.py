import pyotp
from growwapi import GrowwAPI, GrowwFeed

API_KEY = "eyJraWQiOiJaTUtjVXciLCJhbGciOiJFUzI1NiJ9.eyJleHAiOjI1NzczNTI5NTgsImlhdCI6MTc4ODk1Mjk1OCwibmJmIjoxNzg4OTUyOTU4LCJzdWIiOiJ7XCJ0b2tlblJlZklkXCI6XCJiMzVlYTUzYS00YjdjLTQzNzMtYTczMy1iNGIxYTk4Mjk3YmJcIixcInZlbmRvckludGVncmF0aW9uS2V5XCI6XCJlMzFmZjIzYjA4NmI0MDZjODg3NGIyZjZkODQ5NTMxM1wiLFwidXNlckFjY291bnRJZFwiOlwiNzhmOGU2ODctZTlkZS00ZjdhLWIxZDAtYTJjZWM2OTM4MDI4XCIsXCJkZXZpY2VJZFwiOlwiYWE5Y2EyZDMtMjE0YS01MWNiLTljNDQtMzJkZmQ4YTA0ODZkXCIsXCJzZXNzaW9uSWRcIjpcImI4MWRjZTFhLTU4NzYtNGRiOS1hOGFiLTc4ZTg1NzcyOTAxZlwiLFwiYWRkaXRpb25hbERhdGFcIjpcIno1NC9NZzltdjE2WXdmb0gvS0EwYkEwOGpDVEtOUnBidndjQUdnY3gwNkZSTkczdTlLa2pWZDNoWjU1ZStNZERhWXBOVi9UOUxIRmtQejFFQisybTdRPT1cIixcInJvbGVcIjpcImF1dGgtdG90cFwiLFwic291cmNlSXBBZGRyZXNzXCI6XCIyMDIuMS44NS4yNDUsMTcyLjY5Ljg2LjE0MCwzNS4yNDEuMjMuMTIzXCIsXCJ0d29GYUV4cGlyeVRzXCI6MjU3NzM1Mjk1ODA2MyxcInZlbmRvck5hbWVcIjpcImdyb3d3QXBpXCJ9IiwiaXNzIjoiYXBleC1hdXRoLXByb2QtYXBwIn0.CouczUeDED5_qf5zyee1gdeCPKWNLzJl7RLYBt_3tozYdH_TWNhERjjICrrmeSvsxyzTQINX6kdnFb1jj60r0w"       # the long eyJ... value
TOTP_SECRET = "KH7MYBTF22V3SNUJN3OMREF5VMMI2OIO"      # short base32 secret

totp = pyotp.TOTP(TOTP_SECRET).now()

access_token = GrowwAPI.get_access_token(
    api_key=API_KEY,
    totp=totp
)

print("Access token generated")

groww = GrowwAPI(access_token)
print("GrowwAPI initialized")

feed = GrowwFeed(groww)
print("GrowwFeed initialized")


def on_data_received(meta):
    print("\n=== FEED EVENT ===")
    print("META:", repr(meta))

    # Only process F&O order-update messages
    if (
        isinstance(meta, dict)
        and meta.get("feed_type") == "order_updates"
        and meta.get("segment") == groww.SEGMENT_FNO
    ):
        try:
            update = feed.get_fno_order_update()
            print("F&O ORDER UPDATE:", update)
        except Exception as e:
            print("get_fno_order_update ERROR:", repr(e))


print("Subscribing...")
feed.subscribe_fno_order_updates(
    on_data_received=on_data_received
)

print("Starting feed...")
feed.consume()