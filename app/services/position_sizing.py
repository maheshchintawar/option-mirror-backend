"""
Per-trade position sizing based on capital PERCENTAGE used, not a fixed
ratio applied to raw quantity.

WHY: a fixed "B's capital / A's capital" ratio applied blindly to A's
raw quantity assumes every trade deploys the same fraction of A's
capital. In reality, a multi-leg strategy (e.g. CE writing now, PE
writing later) deliberately uses only part of A's capital per leg. The
fixed-ratio approach can't see that and would size B incorrectly.

THE FIX: for each fill, ask Groww directly what % of A's capital this
specific trade actually consumed, then deploy that same % of B's
capital. Recomputed fresh per trade from live margin data -- no manual
input needed.

CRITICAL, CONFIRMED-AGAINST-REAL-DATA CAVEAT: get_order_margin_details()
does NOT return the isolated margin for just the order you pass it --
it returns margin for your WHOLE PORTFOLIO as if that order were added
to your existing positions (this is standard real-world SPAN portfolio
margining behavior, not a bug in Groww's API). Confirmed by direct
comparison: a real account with Rs.31.6L already in use showed
total_requirement of Rs.32.8L for one more NIFTY lot -- the difference,
~Rs.1.18L, matched the user's own real-world expectation for that
order's true incremental cost almost exactly. So every call here
computes the INCREMENTAL margin as (total_requirement - current usage
before this order), never total_requirement directly.

Formula (already_executed=True -- a fill that already happened, or a
currently-held position, e.g. live mirroring and reconciliation):
  1. margin_used_a = INCREMENTAL margin for THIS quantity on A (total
     portfolio-inclusive requirement minus A's current usage BEFORE
     this trade -- see _get_incremental_order_margin)
  2. a_capital_before = A's current available balance + margin_used_a
     (current balance already has this trade's margin deducted, since
     the trade already happened)
  3. pct_of_a_used = margin_used_a / a_capital_before
  4. target_capital_b = pct_of_a_used * B's current available balance
  5. margin_per_lot_b = INCREMENTAL margin for ONE LOT of the same
     contract on B
  6. mirrored_qty = floor(target_capital_b / margin_per_lot_b) * lot_size

For already_executed=False (a HYPOTHETICAL trade being previewed, not
yet placed -- e.g. the sizing preview tool): A's current balance
already IS the pre-trade baseline, nothing should be added back. This
mode also explicitly checks whether A can even afford the trade at all.

CONFIRMED FIELD NAMES (verified against real Groww output):
get_order_margin_details(segment, orders=[{...}]) -- orders is a LIST
of dicts, each needing trading_symbol/quantity/transaction_type/
order_type/product/exchange/price (price required even for MARKET
orders, use 0). Returns {"total_requirement": ..., ...} -- portfolio-
inclusive, see caveat above.

get_available_margin_details()'s fno_margin_details has
option_buy_balance_available and option_sell_balance_available as
SEPARATE figures depending on trade direction (buying options consumes
premium; selling/writing options blocks margin) -- these are NOT the
same pool, so which one we read depends on transaction_type. It also
has net_fno_margin_used -- current total F&O margin already in use
(confirmed negative-signed in real output; take abs()), needed to
back out the incremental margin above.
"""

import math
import logging

from app.services.lot_sizes import get_exchange_for_client, extract_underlying

logger = logging.getLogger(__name__)

# Only size against 99% of B's reported available capital, not the full
# 100% -- a deliberate cushion against normal price movement between
# when this is calculated and when the order actually reaches Groww.
# Without it, a small, ordinary premium move in that gap could push the
# real margin requirement just over what's available and cause a
# rejection -- cheaper to give up 1% of position size than to build (and
# maintain) failure-recovery logic for that case.
CAPITAL_SAFETY_BUFFER = 0.99


class InsufficientCapitalError(Exception):
    """Raised only in preview mode -- A genuinely cannot afford this hypothetical trade."""

    def __init__(self, margin_required: float, capital_available: float):
        self.margin_required = margin_required
        self.capital_available = capital_available
        super().__init__(
            f"A doesn't have enough capital for this: needs Rs.{margin_required:,.2f}, "
            f"has Rs.{capital_available:,.2f} available."
        )


def _fno_balance_field(transaction_type: str) -> str:
    return "option_sell_balance_available" if transaction_type == "SELL" else "option_buy_balance_available"


def get_existing_position_margin(client, symbols_qty_txn: list[tuple], segment: str, current_fno_margin_used: float) -> float:
    """
    Measures an EXISTING position's (or matched group of positions')
    real, current margin cost -- by simulating CLOSING it (opposite-
    direction orders for the same quantity) and measuring the real drop
    in total margin, rather than simulating ADDING one more copy (the
    trick used everywhere else in this file, for a brand-new trade that
    doesn't exist yet).

    WHY: the "add one more" trick assumes margin scales linearly with
    position size -- reasonable for a typically-smaller, fresh trade,
    but confirmed via a real incident to break down for an ALREADY-LARGE
    existing position: doubling a 1950-lot position isn't necessarily 2x
    the margin, so "the doubled cost minus the current cost" doesn't
    reliably equal "this position's own true share of current capital".
    Reconciliation specifically deals with positions that already exist
    on A -- so, unlike live mirroring sizing a brand-new fill, there's a
    real, DIRECT way to measure this: simulate closing it and see the
    real, actual drop, with no extrapolation or doubling assumption at
    all.

    symbols_qty_txn: each (trading_symbol, quantity, transaction_type,
    product) tuple for the EXISTING position(s) -- transaction_type here
    is the CLOSING direction (opposite of how the position is actually
    held), e.g. BUY orders to close an existing SELL position.
    """
    orders = [{
        "trading_symbol": symbol, "quantity": qty, "transaction_type": txn_type,
        "order_type": client.ORDER_TYPE_MARKET, "product": product,
        "exchange": get_exchange_for_client(symbol, client), "price": 0,
    } for symbol, qty, txn_type, product in symbols_qty_txn]

    response = client.get_order_margin_details(segment=segment, orders=orders)
    margin_after_closing = float(response["total_requirement"])

    this_position_cost = abs(current_fno_margin_used) - margin_after_closing
    result = max(this_position_cost, 0.0)

    logger.info(
        "EXISTING POSITION MARGIN symbols=%s current_fno_used=%.2f margin_after_closing=%.2f -> this_position_cost=%.2f",
        [s for s, _, _, _ in symbols_qty_txn], current_fno_margin_used, margin_after_closing, result,
    )
    return result


def _get_incremental_batch_margin(client, orders: list[dict], current_fno_margin_used: float) -> float:
    """
    Same idea as _get_incremental_order_margin, but for MULTIPLE orders
    placed together in one request -- correctly captures any cross-
    margin/hedging benefit Groww's own SPAN margining gives a combined
    basket (e.g. a PE and a CE on the same underlying placed together as
    one strategy), which summing each leg's own SEPARATELY-calculated
    incremental margin cannot see.

    Found necessary via a real incident: a genuine two-leg SENSEX basket
    order (a strangle) was halted by the watchdog with a 46.6% mismatch
    -- the formula's sum of each leg's own incremental margin came out
    to roughly DOUBLE what was actually consumed on A, because summing
    independent per-leg calculations misses the margin discount Groww
    gives the combined position. Calculating the whole batch's margin in
    ONE request instead correctly reflects that discount, the same way
    it's already reflected in A's real observed capital change.
    """
    response = client.get_order_margin_details(segment=orders[0]["segment"], orders=[
        {k: v for k, v in order.items() if k != "segment"} for order in orders
    ])
    total_requirement = float(response["total_requirement"])
    incremental = total_requirement - abs(current_fno_margin_used)
    result = max(incremental, 0.0)
    logger.info(
        "BATCH MARGIN CALC symbols=%s total_requirement=%.2f current_fno_used=%.2f -> incremental=%.2f",
        [o["trading_symbol"] for o in orders], total_requirement, current_fno_margin_used, result,
    )
    return result


def _get_incremental_order_margin(
    client, trading_symbol: str, quantity: int, transaction_type: str, product: str,
    exchange: str, segment: str, current_fno_margin_used: float,
) -> float:
    """
    Returns the TRUE incremental margin this order would add -- see
    module docstring's caveat. get_order_margin_details() returns
    portfolio-inclusive total_requirement; subtract what's already in
    use (before this order) to isolate just this order's real cost.

    Floored at 0: a genuinely hedging order could in principle reduce
    total portfolio margin (a real, if rare, portfolio-margining
    effect), but a negative "cost" has no sane meaning for our sizing
    formula, so we treat that case as negligible incremental cost
    rather than letting it produce a nonsensical result.
    """
    response = client.get_order_margin_details(
        segment=segment,
        orders=[{
            "trading_symbol": trading_symbol,
            "quantity": quantity,
            "transaction_type": transaction_type,
            "order_type": client.ORDER_TYPE_MARKET,
            "product": product,
            "exchange": exchange,
            "price": 0,
        }],
    )
    total_requirement = float(response["total_requirement"])
    incremental = total_requirement - abs(current_fno_margin_used)
    result = max(incremental, 0.0)
    logger.info(
        "MARGIN CALC symbol=%s qty=%s txn=%s total_requirement=%.2f current_fno_used=%.2f -> incremental=%.2f",
        trading_symbol, quantity, transaction_type, total_requirement, current_fno_margin_used, result,
    )
    return result


def get_capital_snapshot(source_client, dest_client, transaction_type: str) -> tuple[float | None, float | None]:
    """
    Quick snapshot of A's and B's current total available capital (the
    balance side matching transaction_type) -- for retroactive debugging
    of a trade or correction's sizing decision after the fact. Requested
    specifically so a mismatched or halted multi-leg basket can be
    diagnosed later without needing to catch it live in the log file.

    Returns (None, None) rather than raising if either fetch fails --
    this is a nice-to-have diagnostic, never worth blocking or failing a
    real trade over.
    """
    balance_field = _fno_balance_field(transaction_type)
    a_capital = b_capital = None
    try:
        a_capital = float(source_client.get_available_margin_details()["fno_margin_details"][balance_field])
    except Exception as e:
        logger.warning("CAPITAL SNAPSHOT -- could not fetch A's capital: %s", e)
    try:
        b_capital = float(dest_client.get_available_margin_details()["fno_margin_details"][balance_field])
    except Exception as e:
        logger.warning("CAPITAL SNAPSHOT -- could not fetch B's capital: %s", e)
    return a_capital, b_capital


def calculate_reconciliation_target_quantity(
    source_client, dest_client, batch_items: list[dict],
    a_current_fno_used: float, formula_total: float,
    b_existing_qty_by_symbol: dict,
) -> tuple[int, float, float] | None:
    """
    RECONCILIATION-ONLY sibling of calculate_mirrored_quantity_for_batch
    -- deliberately a SEPARATE function, never used by live mirroring's
    watchdog, so a problem here can never affect real-time trade
    placement.

    THE BUG THIS FIXES: calculate_mirrored_quantity_for_batch compares
    A's %-of-TOTAL-capital against B's FREE-only capital -- correct for
    live mirroring (sizing NEW capital to deploy from what's currently
    available), but wrong for reconciliation, which is asking "what
    should B's TOTAL, final position be" for a position B may ALREADY
    hold. Confirmed via a real incident: A's position used 88% of A's
    TOTAL capital (used+free), but that 88% was then applied to B's
    free-only balance (~5.9L) instead of B's total capital (~38.9L,
    since B already had ~32.9L tied up in this very position) --
    producing a drastically undersized target and a real, executed
    over-correction.

    THE FIX: measure B's OWN existing position's real cost the same
    close-simulation way as A's side, then use B's free + that existing
    cost as B's TRUE total capital for the comparison -- apples to
    apples with how A's side is measured, instead of comparing A's total
    against B's free-only.

    b_existing_qty_by_symbol: {trading_symbol: B's ACTUAL current
    quantity} for each item in batch_items -- B's real position size may
    differ from A's (that's exactly what's being reconciled), so this
    must be B's own true current quantity, not A's.

    Same None-return convention as calculate_mirrored_quantity_for_batch
    for a batch that doesn't share lot_size/transaction_type/qty.
    """
    lot_sizes = {item["lot_size"] for item in batch_items}
    transaction_types = {item["transaction_type"] for item in batch_items}
    entry_qtys = {item["entry_qty"] for item in batch_items}
    if len(lot_sizes) != 1 or len(transaction_types) != 1 or len(entry_qtys) != 1:
        logger.warning(
            "RECONCILIATION TARGET SIZING SKIPPED -- legs don't share lot_size/transaction_type/entry_qty "
            "(lot_sizes=%s, txn_types=%s, entry_qtys=%s)",
            lot_sizes, transaction_types, entry_qtys,
        )
        return None

    lot_size = lot_sizes.pop()
    transaction_type = transaction_types.pop()
    balance_field = _fno_balance_field(transaction_type)

    a_margin_details = source_client.get_available_margin_details()["fno_margin_details"]
    a_capital_current = float(a_margin_details[balance_field])
    a_capital_before = a_capital_current + formula_total

    if a_capital_before <= 0:
        return 0, 0.0, 0.0

    pct_of_a_used = formula_total / a_capital_before

    b_margin_details = dest_client.get_available_margin_details()["fno_margin_details"]
    b_free_capital = float(b_margin_details[balance_field])
    b_current_fno_used = float(b_margin_details["net_fno_margin_used"])

    # B's OWN existing position, measured via the same close-simulation
    # principle as A's side -- NOT B's free balance alone.
    closing_txn_type = "SELL" if transaction_type == "BUY" else "BUY"
    b_existing_qtys = {b_existing_qty_by_symbol.get(item["trading_symbol"], 0) for item in batch_items}
    if len(b_existing_qtys) == 1 and b_existing_qtys != {0}:
        b_existing_qty = b_existing_qtys.pop()
        b_closing_orders = [(item["trading_symbol"], b_existing_qty, closing_txn_type, item["product"]) for item in batch_items]
        b_existing_position_cost = get_existing_position_margin(dest_client, b_closing_orders, dest_client.SEGMENT_FNO, b_current_fno_used)
    else:
        # B holds none of this yet (or an inconsistent qty across legs,
        # which shouldn't normally happen) -- nothing existing to add.
        b_existing_position_cost = 0.0

    b_capital_total = (b_free_capital + b_existing_position_cost) * CAPITAL_SAFETY_BUFFER
    target_capital_b = pct_of_a_used * b_capital_total

    logger.info(
        "RECONCILIATION TARGET SIZING symbols=%s b_free_capital=%.2f b_existing_position_cost=%.2f "
        "b_capital_total=%.2f pct_of_a_used=%.4f -> target_capital_b=%.2f",
        [item["trading_symbol"] for item in batch_items], b_free_capital, b_existing_position_cost,
        b_capital_total, pct_of_a_used, target_capital_b,
    )

    # THE FIX (verified against real account data via a standalone test
    # script before being wired in here, after several earlier attempts
    # at this exact step were each found wrong against real numbers):
    # instead of pricing ONE lot and dividing the target by it (which
    # assumes margin scales linearly per lot -- confirmed false at this
    # scale via real data: one additional lot on top of an already-large
    # position cost roughly DOUBLE the average per-lot cost), directly
    # measure the REAL, absolute margin for a RANGE of candidate target
    # quantities -- via the actual net order that would take B from its
    # current position to each candidate -- and pick whichever
    # candidate's real, measured cost lines up with the target, with no
    # linear-scaling assumption anywhere in this step.
    base_margin_b = abs(b_current_fno_used) - b_existing_position_cost  # margin if B held ZERO of this group

    def margin_at_target_qty(target_qty: int) -> float:
        """Real, direct margin if B held target_qty of each symbol
        (same direction as A) instead of its current amount -- via the
        actual net order that would take it there. b_existing_qty_by_symbol
        holds UNSIGNED quantities (abs()'d by the caller), matching how
        every leg here shares the same transaction_type."""
        orders = []
        for item in batch_items:
            symbol = item["trading_symbol"]
            current_unsigned = b_existing_qty_by_symbol.get(symbol, 0)
            delta = target_qty - current_unsigned  # both unsigned, same direction as `transaction_type`
            if delta == 0:
                continue
            # delta > 0 means B needs MORE of the position -- same
            # direction as transaction_type. delta < 0 means reducing it
            # -- the opposite direction.
            txn = transaction_type if delta > 0 else ("SELL" if transaction_type == "BUY" else "BUY")
            orders.append({
                "trading_symbol": symbol, "quantity": abs(delta), "transaction_type": txn,
                "order_type": dest_client.ORDER_TYPE_MARKET, "product": item["product"],
                "exchange": get_exchange_for_client(symbol, dest_client), "price": 0,
            })
        if not orders:
            return abs(b_current_fno_used)
        response = dest_client.get_order_margin_details(segment=dest_client.SEGMENT_FNO, orders=orders)
        return float(response["total_requirement"])

    b_existing_qty_values = set(b_existing_qty_by_symbol.values())
    b_existing_qty = b_existing_qty_values.pop() if len(b_existing_qty_values) == 1 else 0
    if b_existing_qty > 0 and b_existing_position_cost > 0:
        naive_per_lot = b_existing_position_cost / (b_existing_qty / lot_size)
    else:
        # Nothing existing to anchor a naive estimate against -- fall
        # back to pricing one lot fresh, just to seed a reasonable
        # starting point for the search below (the search itself is
        # what actually determines the real answer, this only decides
        # WHERE to start looking).
        one_lot_orders = [{
            "trading_symbol": item["trading_symbol"], "quantity": lot_size, "transaction_type": transaction_type,
            "order_type": dest_client.ORDER_TYPE_MARKET, "product": item["product"],
            "exchange": get_exchange_for_client(item["trading_symbol"], dest_client), "price": 0,
        } for item in batch_items]
        one_lot_response = dest_client.get_order_margin_details(segment=dest_client.SEGMENT_FNO, orders=one_lot_orders)
        naive_per_lot = max(float(one_lot_response["total_requirement"]) - base_margin_b, 1.0)

    naive_estimate_lots = max(int(target_capital_b / naive_per_lot), 0) if naive_per_lot > 0 else 0

    best_qty, best_diff = 0, float("inf")
    search_lo = max(naive_estimate_lots - 10, 0)
    search_hi = naive_estimate_lots + 11
    for lots in range(search_lo, search_hi):
        candidate_qty = lots * lot_size
        measured_total = margin_at_target_qty(candidate_qty)
        marginal_cost = max(measured_total - base_margin_b, 0.0)
        diff = target_capital_b - marginal_cost
        if 0 <= diff < best_diff:
            best_diff = diff
            best_qty = candidate_qty

    logger.info(
        "RECONCILIATION TARGET SIZING RESULT (direct-measurement search) symbols=%s search_range=%s-%s lots -> mirrored_qty=%s",
        [item["trading_symbol"] for item in batch_items], search_lo, search_hi - 1, best_qty,
    )

    return best_qty, pct_of_a_used, float(best_qty)


def calculate_mirrored_quantity_for_batch(
    source_client, dest_client, batch_items: list[dict],
    a_current_fno_used: float, formula_total: float,
) -> tuple[int, float, float] | None:
    """
    Whole-basket sizing for a multi-leg batch (a Groww basket order, or
    any multiple entries our own 0.5-2s batching grouped together).

    WHY: sizing each leg independently (the older approach) can produce
    DIFFERENT quantities per leg even when A placed the SAME quantity on
    every leg -- since a PE and a CE etc. usually have different per-lot
    costs individually. Confirmed via a real trade: A sold 520 of both a
    PE and a CE together, but independent per-leg sizing produced 480 on
    one and 400 on the other, leaving the strategy's shape on B lopsided
    compared to A's, and leaving margin on the table by never capturing
    whatever cross-margin/hedging discount B's own margining would give
    the combined position (the same kind of discount the watchdog's
    formula-side calculation was already fixed to capture).

    THE FIX: price ONE SET (one lot of EVERY leg together) as a single
    combined request to B, then divide one shared budget by that
    combined per-set cost -- the SAME lot count applies to every leg,
    keeping the strategy's shape intact and correctly reflecting B's own
    combined pricing rather than each leg's cost in isolation.

    Returns None (caller should fall back to per-leg sizing instead) if
    the batch's legs don't share both the same lot_size and the same
    transaction_type -- the "one set" concept doesn't cleanly apply to a
    batch mixing directions or different underlyings, and forcing it
    would risk a worse answer than just sizing each leg on its own.
    """
    lot_sizes = {item["lot_size"] for item in batch_items}
    transaction_types = {item["transaction_type"] for item in batch_items}
    entry_qtys = {item["entry_qty"] for item in batch_items}
    if len(lot_sizes) != 1 or len(transaction_types) != 1 or len(entry_qtys) != 1:
        logger.warning(
            "BATCH SIZING SKIPPED -- legs don't share lot_size/transaction_type/entry_qty "
            "(lot_sizes=%s, txn_types=%s, entry_qtys=%s), falling back to per-leg sizing "
            "-- e.g. a deliberate ratio spread with unequal legs shouldn't be forced equal",
            lot_sizes, transaction_types, entry_qtys,
        )
        return None

    lot_size = lot_sizes.pop()
    transaction_type = transaction_types.pop()
    balance_field = _fno_balance_field(transaction_type)

    a_margin_details = source_client.get_available_margin_details()["fno_margin_details"]
    a_capital_current = float(a_margin_details[balance_field])
    # Same "reconstruct before from after" logic as the single-leg
    # formula -- this batch has already executed on A by the time we're
    # sizing it, so a_capital_current already has formula_total deducted.
    a_capital_before = a_capital_current + formula_total

    if a_capital_before <= 0:
        return 0, 0.0, 0.0

    pct_of_a_used = formula_total / a_capital_before

    b_margin_details = dest_client.get_available_margin_details()["fno_margin_details"]
    b_capital_current = float(b_margin_details[balance_field]) * CAPITAL_SAFETY_BUFFER
    b_current_fno_used = float(b_margin_details["net_fno_margin_used"])
    target_capital_b = pct_of_a_used * b_capital_current

    # Price ONE SET -- one lot of every leg together -- as a single
    # combined request, capturing B's own cross-margin discount for
    # holding all legs together (the same principle
    # _get_incremental_batch_margin already applies for the watchdog's
    # formula-side check).
    set_orders = [{
        "trading_symbol": item["trading_symbol"],
        "quantity": lot_size,
        "transaction_type": item["transaction_type"],
        "order_type": dest_client.ORDER_TYPE_MARKET,
        "product": item["product"],
        "exchange": get_exchange_for_client(item["trading_symbol"], dest_client),
        "price": 0,
    } for item in batch_items]
    response = dest_client.get_order_margin_details(segment=dest_client.SEGMENT_FNO, orders=set_orders)
    margin_per_set_b = max(float(response["total_requirement"]) - abs(b_current_fno_used), 0.0)

    if margin_per_set_b <= 0:
        return 0, pct_of_a_used, 0.0

    raw_calculated_qty = (target_capital_b / margin_per_set_b) * lot_size
    num_lots = math.floor(target_capital_b / margin_per_set_b)
    mirrored_qty = num_lots * lot_size

    logger.info(
        "BATCH SIZING symbols=%s a_capital_before=%.2f formula_total=%.2f pct_of_a_used=%.4f "
        "b_capital_current=%.2f target_capital_b=%.2f margin_per_set_b=%.2f -> num_lots=%s mirrored_qty=%s (same for all legs)",
        [item["trading_symbol"] for item in batch_items], a_capital_before, formula_total, pct_of_a_used,
        b_capital_current, target_capital_b, margin_per_set_b, num_lots, mirrored_qty,
    )

    return mirrored_qty, pct_of_a_used, raw_calculated_qty


def _floor_to_lot(qty: int, lot_size: int) -> int:
    return (qty // lot_size) * lot_size


def _option_type(trading_symbol: str) -> str | None:
    if trading_symbol.endswith("PE"):
        return "PE"
    if trading_symbol.endswith("CE"):
        return "CE"
    return None


def _total_matching_quantity(client, segment: str, underlying: str, option_type: str) -> float:
    """Sums abs(quantity) across ALL of a client's open positions sharing
    this underlying (NIFTY/SENSEX) and option type (PE/CE), regardless of
    strike -- e.g. every PE position on NIFTY, added together, as a
    single "total PE exposure" figure for that side."""
    try:
        response = client.get_positions_for_user(segment=segment)
        positions = response.get("positions", response) if isinstance(response, dict) else response
    except Exception:
        return 0.0

    total = 0.0
    for p in positions or []:
        symbol = p.get("trading_symbol") or p.get("tradingSymbol")
        if not symbol:
            continue
        if extract_underlying(symbol) == underlying and _option_type(symbol) == option_type:
            total += abs(float(p.get("quantity", 0)))
    return total


def calculate_hedge_quantity(
    source_client, dest_client, trading_symbol: str, segment: str,
    delta_qty: int, lot_size: int, a_capital_current: float, b_capital_current: float,
) -> tuple[int, float, float]:
    """
    Used specifically when the normal capital-% formula can't apply --
    incremental margin on A came out to zero or negative, because this
    trade genuinely REDUCES overall portfolio risk (e.g. buying a
    protective put against an existing short position) rather than
    consuming additional margin like a normal entry does. Confirmed via
    a real incident: a hedge trade was silently skipped entirely,
    leaving B completely unprotected, because the existing formula
    treats "0 incremental margin" as "0% of A's capital used" -> always
    zero quantity on B, watchdog halt or not.

    Approach, in order:
      1. Find B's and A's TOTAL existing exposure (summed across all
         strikes) in the SAME underlying + option type (e.g. all NIFTY
         PE positions) as this hedge. Use that pair's own B/A ratio,
         applied to this trade's quantity -- this reflects however this
         specific underlying+type has ALREADY been scaled between the
         two accounts, which is a much better anchor than re-deriving a
         fresh percentage from this one trade's own (often tiny) premium.
      2. If B has no matching exposure at all yet, fall back to the
         account-wide capital ratio (B's total capital / A's) instead.
      3. Either way, floor to 1 lot if the result would otherwise round
         to 0 -- a hedge sized at zero provides no protection at all,
         which is worse than a slightly oversized one.

    This is a genuinely different, approximate principle from the normal
    formula (matching an existing relationship rather than deriving a
    fresh percentage) -- an explicit, discussed trade-off for a case the
    normal formula cannot handle at all.
    """
    underlying = extract_underlying(trading_symbol)
    option_type = _option_type(trading_symbol)

    ratio = None
    if underlying and option_type:
        a_matching = _total_matching_quantity(source_client, segment, underlying, option_type)
        b_matching = _total_matching_quantity(dest_client, segment, underlying, option_type)
        # Check b_matching (not a_matching) as the trigger -- A will
        # ALWAYS show a nonzero matching quantity here trivially, since
        # by the time we query, A's own positions list already includes
        # this very hedge trade itself. B having something to anchor
        # against is the real condition for whether a meaningful ratio
        # exists to use, versus needing the fallback.
        if b_matching > 0 and a_matching > 0:
            ratio = b_matching / a_matching
            logger.info(
                "HEDGE SIZING symbol=%s using existing %s %s ratio: B=%s / A=%s = %.4f",
                trading_symbol, underlying, option_type, b_matching, a_matching, ratio,
            )

    if ratio is None:
        ratio = (b_capital_current / a_capital_current) if a_capital_current > 0 else 0.0
        logger.info(
            "HEDGE SIZING symbol=%s no existing matching position on B -- falling back to account-wide capital ratio: %.4f",
            trading_symbol, ratio,
        )

    raw_calculated_qty = delta_qty * ratio
    mirrored_qty = _floor_to_lot(int(raw_calculated_qty), lot_size)
    floored_to_minimum = False
    if mirrored_qty <= 0:
        mirrored_qty = lot_size
        floored_to_minimum = True

    logger.info(
        "HEDGE SIZING RESULT symbol=%s delta_qty=%s ratio=%.4f raw_calculated_qty=%.2f -> mirrored_qty=%s (floored_to_minimum=%s)",
        trading_symbol, delta_qty, ratio, raw_calculated_qty, mirrored_qty, floored_to_minimum,
    )

    return mirrored_qty, ratio, raw_calculated_qty


def calculate_mirrored_quantity(
    source_client,
    dest_client,
    trading_symbol: str,
    transaction_type: str,
    product: str,
    exchange: str,
    segment: str,
    delta_qty: int,
    lot_size: int,
    already_executed: bool = True,
) -> tuple[int, float, float]:
    """
    Returns (mirrored_qty, pct_of_a_capital_used, raw_calculated_qty).

    mirrored_qty is the final, lot-rounded quantity (what actually gets
    placed, or 0 if it rounds down below one lot). raw_calculated_qty is
    the UNROUNDED quantity the capital math produced before flooring to
    a whole number of lots -- kept so a skipped trade (mirrored_qty=0)
    still shows what it *would* have been, e.g. "0.3 lots" vs "0.9
    lots", rather than just a flat, uninformative zero.

    Raises InsufficientCapitalError when already_executed=False and A
    genuinely cannot afford the hypothetical trade -- callers previewing
    a trade should catch this and show it clearly, not let it surface as
    a silently-wrong small percentage.
    """
    balance_field = _fno_balance_field(transaction_type)

    a_margin_details = source_client.get_available_margin_details()["fno_margin_details"]
    a_capital_current = float(a_margin_details[balance_field])
    a_current_fno_used = float(a_margin_details["net_fno_margin_used"])

    margin_used_a = _get_incremental_order_margin(
        source_client, trading_symbol, delta_qty, transaction_type, product, exchange, segment, a_current_fno_used
    )

    if margin_used_a <= 0:
        # A genuine hedge/offsetting trade -- see
        # calculate_hedge_quantity's own docstring for the full
        # rationale. The normal capital-% formula below is mathematically
        # unusable here (it would always compute exactly 0% of A's
        # capital used), so this is a genuinely different sizing
        # approach for this specific, detected case only.
        b_margin_details = dest_client.get_available_margin_details()["fno_margin_details"]
        b_capital_current = float(b_margin_details[balance_field]) * CAPITAL_SAFETY_BUFFER
        return calculate_hedge_quantity(
            source_client, dest_client, trading_symbol, segment, delta_qty, lot_size, a_capital_current, b_capital_current,
        )

    if already_executed:
        # The trade already happened (a real fill, or a currently-held
        # position) -- A's current balance already has it deducted, so
        # reconstruct what A had BEFORE it.
        a_capital_before = a_capital_current + margin_used_a
    else:
        # Hypothetical/not-yet-placed -- current balance already IS the
        # pre-trade baseline. Check affordability explicitly here, since
        # this is the only mode where that check is meaningful.
        if margin_used_a > a_capital_current:
            raise InsufficientCapitalError(margin_used_a, a_capital_current)
        a_capital_before = a_capital_current

    if a_capital_before <= 0:
        return 0, 0.0, 0.0

    pct_of_a_used = margin_used_a / a_capital_before

    b_margin_details = dest_client.get_available_margin_details()["fno_margin_details"]
    b_capital_current = float(b_margin_details[balance_field]) * CAPITAL_SAFETY_BUFFER
    b_current_fno_used = float(b_margin_details["net_fno_margin_used"])
    target_capital_b = pct_of_a_used * b_capital_current

    margin_per_lot_b = _get_incremental_order_margin(
        dest_client, trading_symbol, lot_size, transaction_type, product, exchange, segment, b_current_fno_used
    )
    if margin_per_lot_b <= 0:
        # Can't safely determine per-lot cost (e.g. a hedging effect
        # zeroed it out) -- don't let that translate into an unbounded
        # lot count. Treat as "can't size this safely" rather than
        # guessing.
        return 0, pct_of_a_used, 0.0

    raw_calculated_qty = (target_capital_b / margin_per_lot_b) * lot_size
    num_lots = math.floor(target_capital_b / margin_per_lot_b)
    mirrored_qty = num_lots * lot_size

    logger.info(
        "SIZING BREAKDOWN symbol=%s a_capital_before=%.2f margin_used_a=%.2f pct_of_a_used=%.4f "
        "b_capital_current=%.2f target_capital_b=%.2f margin_per_lot_b=%.2f -> num_lots=%s mirrored_qty=%s",
        trading_symbol, a_capital_before, margin_used_a, pct_of_a_used,
        b_capital_current, target_capital_b, margin_per_lot_b, num_lots, mirrored_qty,
    )

    return mirrored_qty, pct_of_a_used, raw_calculated_qty
