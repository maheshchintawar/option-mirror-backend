"""
Wraps the official `growwapi` SDK. Handles:
  - Generating an access token from (api_key, totp_secret) via pyotp
  - Caching that token and reusing it for the whole day (Groww's access
    tokens expire daily at 6:00 AM IST), rather than regenerating per call
  - One persistent GrowwAPI client instance per account, reused across
    requests instead of re-authenticating every time

NOTE ON SDK METHOD NAMES: GrowwAPI.get_access_token(), groww.place_order(),
groww.get_order_list(), and the GrowwFeed subscribe/get_fno_order_update()
methods are documented directly on Groww's own docs site
(groww.in/trade-api/docs/python-sdk) and are used here as documented.
groww.get_order_detail(groww_order_id=..., segment=...) is inferred by
naming convention from the equivalent documented cURL endpoint
(GET /v1/order/detail/{groww_order_id}) -- this one method name should be
double-checked against the installed `growwapi` package's actual API
(e.g. via `help(GrowwAPI)` or the SDK's own source) the first time this
runs for real, since Groww's docs didn't show the Python method
signature for it directly.

NOTE ON A CONFUSING GROWW NAMING QUIRK: Groww's TOTP auth flow calls
GrowwAPI.get_access_token(api_key=..., totp=...), but the value that goes
in `api_key` here is actually what Groww's own dashboard calls the "TOTP
Token" -- a long JWT-looking string (starts with "eyJ...") -- NOT the
plain API key used by their separate (daily-approval) API-key+secret auth
method. This is exactly the long JWT value stored in our
SourceAccount.encrypted_api_key / DestinationAccount.encrypted_api_key
fields. api_secret is not used by this TOTP flow at all; it's only
relevant to the other auth method, which we're not using.
"""

import threading
import logging
from datetime import datetime, time, timedelta, timezone

import pyotp
from growwapi import GrowwAPI

from app.core.security import decrypt_secret
from app.db.models.account import DestinationAccount, SourceAccount

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
TOKEN_EXPIRY_TIME_IST = time(6, 0)  # Groww access tokens expire daily at 6:00 AM IST


class _CachedClient:
    def __init__(self, client: GrowwAPI, generated_at: datetime):
        self.client = client
        self.generated_at = generated_at

    def is_expired(self) -> bool:
        now_ist = datetime.now(IST)
        # Expired if we've crossed the next 6 AM IST boundary since generation
        next_expiry = datetime.combine(self.generated_at.date(), TOKEN_EXPIRY_TIME_IST, tzinfo=IST)
        if self.generated_at.time() >= TOKEN_EXPIRY_TIME_IST:
            next_expiry += timedelta(days=1)
        return now_ist >= next_expiry


class GrowwClientManager:
    """
    One instance of this lives for the process lifetime. Keeps a cached,
    persistent GrowwAPI client per account id, refreshing the access
    token only once a day rather than on every call.
    """

    def __init__(self):
        self._clients: dict[str, _CachedClient] = {}
        self._lock = threading.Lock()

    def _generate_client(self, api_key: str, totp_secret: str) -> GrowwAPI:
        try:
            totp = pyotp.TOTP(totp_secret).now()
            access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp)
            logger.info("AUTH SUCCESS -- fresh client generated")
            return GrowwAPI(access_token)
        except Exception as e:
            logger.error("AUTH FAILED error=%s", e)
            raise

    def _get_or_refresh(self, cache_key: str, api_key: str, totp_secret: str) -> GrowwAPI:
        with self._lock:
            cached = self._clients.get(cache_key)
            if cached is not None and not cached.is_expired():
                logger.debug("CLIENT CACHE HIT key=%s", cache_key)
                return cached.client

            logger.info("CLIENT CACHE MISS key=%s -- authenticating fresh", cache_key)
            client = self._generate_client(api_key, totp_secret)
            self._clients[cache_key] = _CachedClient(client, datetime.now(IST))
            return client

    def get_client_for_source(self, account: SourceAccount) -> GrowwAPI:
        api_key = decrypt_secret(account.encrypted_api_key)
        totp_secret = decrypt_secret(account.encrypted_totp_secret)
        return self._get_or_refresh(f"source:{account.id}", api_key, totp_secret)

    def get_client_for_destination(self, account: DestinationAccount) -> GrowwAPI:
        api_key = decrypt_secret(account.encrypted_api_key)
        totp_secret = decrypt_secret(account.encrypted_totp_secret)
        return self._get_or_refresh(f"destination:{account.id}", api_key, totp_secret)

    def invalidate(self, cache_key: str):
        """
        Drops a cached client so the next call rebuilds it from whatever
        is currently in the DB. Needed because credentials can change
        mid-day (a rotated TOTP token/secret) -- without this, the old
        cached session keeps getting reused until the next natural
        6 AM IST expiry, silently using stale credentials in the
        meantime (found via a real incident: updated credentials in the
        DB correctly, but the running process kept using the old
        session until restarted).
        """
        with self._lock:
            existed = self._clients.pop(cache_key, None) is not None
            logger.info("CLIENT CACHE INVALIDATE key=%s (had_cached_client=%s)", cache_key, existed)


# Process-wide singleton -- one persistent client pool for the app's lifetime.
groww_client_manager = GrowwClientManager()
