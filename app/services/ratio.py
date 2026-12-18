"""
Computes the quantity-scaling ratio between the active source account and
Account B, based on available capital/margin -- per spec, cached and
refreshed every few minutes rather than rechecked on every single order.

NOTE: uses groww.get_available_margin_details()['clear_cash'] as the
capital figure for now (available free cash). This is a reasonable first
cut, but worth revisiting together once real data is flowing -- "capital"
for ratio purposes could arguably also account for FNO margin already in
use, collateral, etc. Flagging as a decision to sanity-check, not a
hidden assumption.
"""

import threading
import time as time_module
from dataclasses import dataclass

from app.core.config import settings
from app.db.models.account import DestinationAccount, SourceAccount
from app.services.groww_client import groww_client_manager

RATIO_REFRESH_SECONDS = 300  # 5 minutes, per spec ("every few minutes")


@dataclass
class RatioState:
    ratio: float
    manual_override: float | None
    computed_at: float

    @property
    def effective_ratio(self) -> float:
        return self.manual_override if self.manual_override is not None else self.ratio


class RatioService:
    def __init__(self):
        self._state: RatioState | None = None
        self._lock = threading.Lock()
        self._manual_override: float | None = None

    def set_manual_override(self, ratio: float | None):
        """None clears the override and reverts to auto-calculated ratio."""
        with self._lock:
            self._manual_override = ratio
            if self._state is not None:
                self._state.manual_override = ratio

    def has_manual_override(self) -> bool:
        with self._lock:
            return self._manual_override is not None

    def _compute_ratio(self, source_account: SourceAccount, dest_account: DestinationAccount) -> float:
        source_client = groww_client_manager.get_client_for_source(source_account)
        dest_client = groww_client_manager.get_client_for_destination(dest_account)

        source_margin = source_client.get_available_margin_details()
        dest_margin = dest_client.get_available_margin_details()

        source_capital = source_margin.get("clear_cash", 0)
        dest_capital = dest_margin.get("clear_cash", 0)

        if not source_capital:
            raise ValueError("Source account capital is zero or unavailable; cannot compute ratio")

        return dest_capital / source_capital

    def get_ratio(self, source_account: SourceAccount, dest_account: DestinationAccount, force_refresh: bool = False) -> float:
        with self._lock:
            # True fast path: a manual override means we never need the
            # auto-computed (network-calling) value at all.
            if self._manual_override is not None:
                return self._manual_override

            needs_refresh = (
                force_refresh
                or self._state is None
                or (time_module.time() - self._state.computed_at) > RATIO_REFRESH_SECONDS
            )
            if needs_refresh:
                ratio = self._compute_ratio(source_account, dest_account)
                self._state = RatioState(ratio=ratio, manual_override=self._manual_override, computed_at=time_module.time())
            return self._state.effective_ratio


ratio_service = RatioService()
