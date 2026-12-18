# Tomorrow's test checklist (refreshed again, post-margin-fix)

IMPORTANT CONTEXT: today's session found and fixed a real bug in the
sizing formula -- get_order_margin_details() returns your WHOLE
PORTFOLIO's margin (existing positions + the hypothetical order), not
just the new order's isolated cost. Everything computed before the fix
(including earlier "validated against real data" claims about specific
percentages) was directionally correct but had inflated absolute
percentages. The fix is in and cross-verified against real numbers
today (both A's and B's sides independently confirmed to add up
correctly) -- but this is exactly the kind of thing worth re-confirming
once with a completely fresh real trade tomorrow, since today's
verification was all via the preview tool, not an actual live fill.

## Plan B: manual placement fallback (if step 1 is still blocked)

No code change needed for this -- paper mode already runs the exact
same capital-percentage sizing calculation as live mode, it just stops
short of calling place_order(). So if the IP issue isn't resolved by
tomorrow, this still lets you fully verify the sizing logic:

- [ ] `PUT /settings` -- `{"trading_mode": "paper"}`
- [ ] `POST /engine/start` -- `{"mode": "feed"}`
- [ ] Place a real trade on A1
- [ ] `GET /trades` -- note the `mirrored_qty` (this is the real,
      correctly-calculated quantity, computed from live margin data,
      exactly what live mode would have tried to place)
- [ ] Manually verify that quantity looks sane, then place it yourself
      directly in B's Groww app
- [ ] Repeat for a few more trades on A1 -- same as step 4 above, just
      with manual placement on B instead of automatic

**IMPORTANT -- sequencing matters**: our margin calculation always
queries B's REAL live capital from Groww, not a cached/simulated value.
Paper mode only skips place_order() -- it doesn't fake B's balance. So
each cycle must be: place on A -> check /trades -> manually place that
quantity on B -> ONLY THEN place the next trade on A. If you do several
A trades first and place on B afterward in a batch, every calculation
in between would be based on B's stale, not-yet-reduced capital,
overstating quantities for trade #2 onward.

This fully decouples testing the sizing LOGIC from testing order
PLACEMENT (blocked by something outside our code entirely). Once Groww
resolves the IP issue, switch back to trading_mode "live" and the same
trades would place automatically.

## 1. Retry order placement on B (the main blocker)

```
python test_place_order_B.py
```

- [ ] Check if Groww support responded about the IP issue
- [ ] If CONFIRM_PLACE_ORDER is already True, just rerun and press Enter
- [ ] If it succeeds: real confirmation place_order() finally works
- [ ] If it still fails with the same IP error: this needs Groww's
      side resolved before anything else here can move forward

## 2. Preview sizing before placing (now fixed to match the real endpoint)

```
python test_capital_sizing_live.py
```

Fixed today to use already_executed=False (matches the real
/sizing/preview endpoint's semantics) and to handle
InsufficientCapitalError. Edit the trade details to match what you're
about to place on A1, run it first to preview what quantity B would
get. Or just use the UI's Preview Sizing tool directly (Accounts page)
-- same thing, no script needed.

## 3. Full live end-to-end test (the main event)

Only after step 1 succeeds.

- [ ] `GET /settings` -- confirm trading_mode is "live", sync_enabled true
- [ ] `POST /engine/start` -- `{"mode": "feed"}`
- [ ] Place a real trade on A1 (Groww app)
- [ ] `GET /trades` -- check status is "copied" (not "failed" or
      "skipped"), note the mirrored_qty and ratio_used -- with the fix,
      ratio_used should now be a much smaller, more realistic
      percentage than what we saw before the fix
- [ ] Open B's Groww app directly, confirm the order is really there
      with the expected quantity

## 4. Multiple orders, verify proportional sizing (your specific ask)

This is the real test of whether capital-percentage sizing works
correctly across several trades, not just one:

- [ ] Place 2-3 different real trades on A1 over the session (different
      strikes, maybe different underlyings -- NIFTY and SENSEX)
- [ ] After each, check `GET /trades` -- compare the ratio_used and
      mirrored_qty across them
- [ ] Sanity check: a trade using a bigger % of A's capital should
      produce a proportionally bigger B quantity than one using a
      smaller %, given B's capital was similar in both cases

## 5. B's real capital vs. per-lot cost

Now that the margin fix is in, this is worth rechecking with accurate
numbers -- yesterday's "88% used but still 0 lots" read was itself a
product of the bug (inflated percentage from portfolio-inclusive
margin), so it doesn't necessarily reflect B's true capacity. Use the
new Preview Sizing tool in the UI (Accounts page -- pick a strike, see
directly whether B affords at least 1 lot) rather than manual
calculation.

## 6. Reconciliation with real data (never tested live)

```
POST /reconciliation/run-now
```

or the "Resync now" button in the UI. Reconciliation uses the same
now-fixed sizing logic as live mirroring -- this is the first real test
of it against live data, both before and after today's fix.

## 7. Risk monitor (never tested at all, mocked or real)

The daily loss-limit auto-squareoff feature has never actually been
exercised, even with fake data through the API. If there's time:

- [ ] `PUT /settings` -- set a deliberately low `daily_loss_limit` (e.g.
      a small number) just to test the trigger path safely
- [ ] `POST /risk/start` (or the Automation services section in the UI)
- [ ] Watch `GET /risk/events` and `GET /engine/status` (last_checked_pnl)
- [ ] Reset `daily_loss_limit` back to null/your real value afterward

## New UI features to try (built today, not yet clicked through live)

- [ ] Kill switch in the top status bar (Pause/Resume sync, with confirm)
- [ ] Engine Health panel on Accounts page (live event count, last fill delta)
- [ ] Automation services section (risk monitor / reconciliation start-stop)
- [ ] Preview Sizing tool with the strike-price dropdown (Underlying ->
      Expiry -> Strike -> CE/PE) -- confirmed working for NIFTY, SENSEX
      uses the same code path but hasn't been independently verified
- [ ] Users page (admin) -- confirm your account list looks right
- [ ] Source account Deactivate button

## Notes

- Keep quantities as small as the lot size allows for every live test.
- If step 1 fails again with the same IP error, stop there and escalate
  with Groww support rather than working around it -- everything past
  step 1 depends on it.
