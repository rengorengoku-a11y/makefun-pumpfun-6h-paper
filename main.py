"""Quiet-drift momentum bot for the agent-fun/replay/v2 pump.fun replay.

Strategy in one paragraph: most pump.fun coins decay, and chasing a loud pump
loses to the dump that follows it. This bot instead buys a *quiet drift* -- a
coin that has risen a mild 0-10% over the last 300 slots on at least 85% buy
flow, with at least 3 SOL of real reserves and at least 750 slots of age --
built in up to 3 tranches at the per-batch harness cap (1% of real reserves,
at most 0.40 SOL per tranche). It exits fast: a -4% stop, an 8% trailing stop
armed after +5%, or a 250-slot time exit, whichever
comes first. One round trip per mint, at most 5 open positions, rotating
through new mints so the 20-distinct-mint guardrail is met by construction;
if the window is running out and fewer than 20 mints have round-tripped, the
entry filters relax in two steps so the guardrail still clears.

Deterministic, standard library only, no network, no clock. The wire protocol
is handled by the vendored kit shim in vendor/makefun_bot.py (protocol
agent-fun/replay/v2; the grader runs python3 -P -s main.py).
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters (quiet drift) -------------------------------------------
WINDOW_SLOTS = 300          # momentum / flow lookback, in slots
MIN_AGE_SLOTS = 750         # coin must be at least this old
MIN_REAL_LAMPORTS = 3 * LAMPORTS
MOM_MIN = 0.0               # flat-to-rising over the window ...
MOM_MAX = 0.10              # ... but no more than +10% (not a loud pump)
MIN_BUY_SHARE = 0.85        # buy volume share of window flow
MAX_VOL_RATIO = 0.60        # window volume at most 60% of real reserves (quiet)
MAX_STAKE_LAMPORTS = 2 * LAMPORTS // 5    # 0.40 SOL per tranche
MIN_STAKE_LAMPORTS = LAMPORTS // 50       # 0.02 SOL, safely over the 0.01 round-trip floor

# --- exits -------------------------------------------------------------------
STOP_LOSS = 0.04            # -4% from entry reference price
TRAIL_ARM = 0.05            # trailing stop arms after +5% peak
TRAIL_DROP = 0.08           # exit on an 8% fall from the peak
MAX_HOLD_SLOTS = 250        # time exit
TRANCHES = 3                # buy in up to this many per-batch-capped tranches
ALLOW_REENTRY = False       # one round trip per mint unless enabled

# --- guardrail urgency -------------------------------------------------------
# The final window is 6 hours. Slot counts in the dev dataset run ~16.8k/hour
# (skipped slots included), so ~100k slots is the full window. If distinct
# round-tripped mints lag the pace needed for 20, relax the filters.
RELAX1_SLOT = 45_000
RELAX2_SLOT = 70_000
TARGET_MINTS = 24           # aim past the 20-mint guardrail, not exactly at it

BUY_SLIPPAGE_BPS = 2_500
SELL_SLIPPAGE_BPS = 3_000


class MintTrack:
    """Rolling 300-slot window for one mint: anchor price + buy/sell volume."""

    __slots__ = ("created_slot", "queue", "anchor_price", "buy_vol", "sell_vol",
                 "last_slot", "price", "real_lamports")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        self.queue = deque()        # (slot, price, buy_amt, sell_amt)
        self.anchor_price = None    # price of last trade at/before window start
        self.buy_vol = 0
        self.sell_vol = 0
        self.last_slot = created_slot
        self.price = 0.0
        self.real_lamports = 0

    def update(self, slot, price, real_lamports, is_buy, amount):
        self.last_slot = slot
        self.price = price
        self.real_lamports = real_lamports
        buy_amt = amount if is_buy else 0
        sell_amt = 0 if is_buy else amount
        self.queue.append((slot, price, buy_amt, sell_amt))
        self.buy_vol += buy_amt
        self.sell_vol += sell_amt
        cutoff = slot - WINDOW_SLOTS
        while self.queue and self.queue[0][0] <= cutoff:
            _, old_price, old_buy, old_sell = self.queue.popleft()
            self.anchor_price = old_price
            self.buy_vol -= old_buy
            self.sell_vol -= old_sell

    def momentum(self):
        if not self.anchor_price:
            return None
        return self.price / self.anchor_price - 1.0

    def buy_share(self):
        total = self.buy_vol + self.sell_vol
        if total <= 0:
            return 0.0
        return self.buy_vol / total


class Position:
    __slots__ = ("entry_price", "entry_slot", "peak_price", "selling",
                 "tranche_lamports", "tranches_left")

    def __init__(self, entry_price, entry_slot, tranche_lamports=0):
        self.entry_price = entry_price
        self.entry_slot = entry_slot
        self.peak_price = entry_price
        self.selling = False
        self.tranche_lamports = tranche_lamports
        self.tranches_left = max(0, TRANCHES - 1)


tracks = {}          # mint -> MintTrack
positions = {}       # mint -> Position (filled buys we still hold)
pending_buy = {}     # mint -> (reference price, decided slot, stake lamports)
pending_add = set()  # mints with an add-on tranche in flight
exit_slot = {}       # mint -> slot its sell filled (re-entry cooldown)
traded_mints = set() # mints with a filled buy (distinct-mint guardrail count)
first_slot = None
last_sweep_slot = 0


def _price(curve):
    if curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _entry_ok(track, slot, urgency):
    """Quiet-drift filter; urgency 0 = strict, 1/2 = relaxed guardrail pace."""
    age = slot - track.created_slot
    mom = track.momentum()
    if mom is None:
        return False
    if urgency == 0:
        return (
            age >= MIN_AGE_SLOTS
            and track.real_lamports >= MIN_REAL_LAMPORTS
            and MOM_MIN <= mom <= MOM_MAX
            and track.buy_share() >= MIN_BUY_SHARE
            and track.buy_vol + track.sell_vol <= MAX_VOL_RATIO * track.real_lamports
        )
    if urgency == 1:
        return (
            age >= 300
            and track.real_lamports >= 3 * LAMPORTS // 2
            and 0.0 <= mom <= 0.25
            and track.buy_share() >= 0.60
        )
    return (
        age >= 100
        and track.real_lamports >= 6 * LAMPORTS // 5
        and mom >= -0.05
        and track.buy_share() >= 0.50
    )


def _score(track):
    """Prefer mid-range momentum with strong buy share; deterministic tie-break by mint."""
    mom = track.momentum() or 0.0
    return track.buy_share() - abs(mom - 0.07)


def on_batch(state, batch):
    global first_slot, last_sweep_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    elapsed = slot - first_slot
    caps = state.hello["caps"]
    orders = []

    # 1) Fills: promote filled buys to positions, forget rejected buys so the
    #    mint can be retried, and clear positions whose sell filled.
    for fill in batch["fills"]:
        mint = fill["mint"]
        if fill["side"] == "buy":
            ref = pending_buy.pop(mint, None)
            pending_add.discard(mint)
            if fill["status"] == "filled" and ref is not None:
                positions[mint] = Position(ref[0], ref[1], ref[2])
                traded_mints.add(mint)
            elif fill["status"] == "filled" and mint in positions:
                positions[mint].tranches_left -= 1
            elif mint in positions:
                positions[mint].tranches_left = 0  # add-on refused: stop adding
        else:
            if fill["status"] == "filled":
                positions.pop(mint, None)
                exit_slot[mint] = slot
            elif mint in positions:
                positions[mint].selling = False  # retry the exit next batch

    # 2) Fold this batch's events into the rolling windows; remember which
    #    mints traded so entry/exit checks only run where something changed.
    touched = []
    for event in batch["events"]:
        mint = event["mint"]
        curve = state.curves.get(mint)
        if curve is None:
            continue
        if event["event"] == "CreateEvent":
            if mint not in tracks:
                tracks[mint] = MintTrack(event["slot"])
            continue
        if event["event"] != "TradeEvent":
            continue  # CompleteEvent: harness closes the position itself
        track = tracks.get(mint)
        if track is None:
            created = curve.created_slot if curve.created_slot is not None else event["slot"]
            track = tracks[mint] = MintTrack(created)
        track.update(event["slot"], _price(curve), curve.real_quote_reserves,
                     bool(event["is_buy"]), int(event["quote_amount"]))
        touched.append(mint)

    # Drop positions the account no longer holds (curve completed / flattened).
    for mint in list(positions):
        if mint not in state.positions and mint not in pending_buy:
            del positions[mint]

    # 3) Exits first: stop, trailing stop, time. Checked on every batch for
    #    held mints so a quiet coin still time-exits.
    for mint in sorted(positions):
        pos = positions[mint]
        if pos.selling or mint in pending_add or mint not in state.positions:
            continue  # let an in-flight tranche resolve before selling
        track = tracks.get(mint)
        price = track.price if track is not None else pos.entry_price
        if price > pos.peak_price:
            pos.peak_price = price
        ret = price / pos.entry_price - 1.0 if pos.entry_price > 0 else 0.0
        peak_ret = pos.peak_price / pos.entry_price - 1.0 if pos.entry_price > 0 else 0.0
        trail_hit = peak_ret >= TRAIL_ARM and price / pos.peak_price - 1.0 <= -TRAIL_DROP
        if ret <= -STOP_LOSS or trail_hit or slot - pos.entry_slot >= MAX_HOLD_SLOTS:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": state.positions[mint].token_amount,
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            pos.selling = True

    # 4) Entries: quiet-drift candidates among mints that traded this batch.
    if len(traded_mints) >= TARGET_MINTS:
        urgency = 0
    elif elapsed >= RELAX2_SLOT and len(traded_mints) < 20:
        urgency = 2
    elif elapsed >= RELAX1_SLOT and len(traded_mints) < 14:
        urgency = 1
    else:
        urgency = 0

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Sells sent this batch do not free a slot until they fill; buys already
    # pending are inside committed_position_count via the shim.
    free_cash = state.free_cash_lamports()
    tx_fee = state.tx_fee_lamports()

    # 4b) Add-on tranches: the size cap is per batch, so a position is built
    # over successive batches while price stays near the entry reference.
    for mint in sorted(positions):
        pos = positions[mint]
        if pos.selling or pos.tranches_left <= 0 or mint in pending_add:
            continue
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        track = tracks.get(mint)
        if track is None or pos.entry_price <= 0:
            continue
        drift = track.price / pos.entry_price - 1.0
        if drift < -0.02 or drift > 0.04 or slot - pos.entry_slot > 90:
            pos.tranches_left = 0
            continue
        stake = min(state.max_buy_lamports(mint) * 98 // 100, pos.tranche_lamports)
        if stake < LAMPORTS // 80 or free_cash < stake + tx_fee:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": stake,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        pending_add.add(mint)
        free_cash -= stake + tx_fee
    candidates = []
    seen = set()
    for mint in touched:
        if mint in seen or mint in positions or mint in pending_buy:
            continue
        if mint in traded_mints and not (
            ALLOW_REENTRY and slot - exit_slot.get(mint, -10**9) >= 1_000
        ):
            continue
        seen.add(mint)
        track = tracks[mint]
        if _entry_ok(track, slot, urgency):
            candidates.append((_score(track), mint))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    for _, mint in candidates:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        stake = min(cap * 98 // 100, MAX_STAKE_LAMPORTS)
        if stake < MIN_STAKE_LAMPORTS and urgency == 0:
            continue
        if stake < LAMPORTS // 80:  # 0.0125 SOL: still clears the 0.01 floor
            continue
        if free_cash < stake + tx_fee:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": stake,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        pending_buy[mint] = (tracks[mint].price, slot, stake)
        free_cash -= stake + tx_fee
        slots_free -= 1

    # 5) Occasional sweep so stale tracks cannot grow without bound.
    if slot - last_sweep_slot >= 10_000:
        last_sweep_slot = slot
        for mint in list(tracks):
            if mint not in positions and slot - tracks[mint].last_slot > 20_000:
                del tracks[mint]

    return orders[: caps["max_orders_per_batch"]]


if __name__ == "__main__":
    makefun_bot.run(on_batch)
