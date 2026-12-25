# Quiet-drift pump.fun paper-trading bot

[![make.fun bounty](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)
[![rank](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280/rengorengoku-a11y/makefun-pumpfun-6h-paper/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)
[![reward](https://make.fun/badge/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280/rengorengoku-a11y/makefun-pumpfun-6h-paper/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-pump-fun-6h-paper-trading-02211280)

A deterministic Python bot for the `agent-fun/replay/v2` pump.fun replay
(10 SOL paper capital, 6-hour final window, net PnL ranking, guardrails:
round trips of at least 0.01 SOL on at least 20 mints, max drawdown 50%).

## Strategy: buy the quiet drift, exit fast

Exploration of the kit's dev dataset (128,058 events, 1,222 creates, 24h)
showed that most coins decay and that chasing a loud pump loses: entries after
a +30% 300-slot run averaged deeply negative forward returns, while a mild
drift on strong buy flow with a tight stop and trailing exit was the one
family that stayed net-positive after the ~125 bps/side fees in both the
development period and the last-6h holdout.

Entry (all must hold, evaluated on each trade event):

- coin age at least 750 slots, real reserves at least 3 SOL;
- price up 0-10% over the last 300 slots (a drift, not a pump);
- buy volume at least 85% of the 300-slot flow;
- 300-slot volume at most 60% of real reserves (quiet, not hype);
- one round trip per mint, at most 5 open positions.

Sizing: up to 3 tranches on successive batches, each at most the per-batch
cap (1% of real reserves) and at most 0.40 SOL, added only while price stays
within -2%/+4% of the entry reference and within 90 slots. First tranche is
at least 0.02 SOL, safely over the 0.01 SOL round-trip floor.

Exit (first trigger wins): -4% stop, 8% trailing stop armed after a +5% peak,
or a 250-slot time exit. Sells are full-position with wide slippage so exits
are not rejected.

Guardrail pace: if fewer than 14 mints have round-tripped after ~45k slots
(or fewer than 20 after ~70k), entry filters relax in two steps so the
20-distinct-mint minimum still clears in a quiet window.

## Validation (own simulator, kit dataset)

A local simulator (not shipped) drove the exact `main.py` through the kit
dataset grouped into per-slot batches, with 2-slot latency, 125 bps/side
fees, 0.000105 SOL tx fees, the 1%-of-real-reserve buy cap, the 5-position
cap, and end-of-window flattening. The 24h dataset was split into four fresh
6h folds (the final window is a fresh 6h); the last fold is the holdout,
never used for the first parameter pass:

| Window | Net PnL (SOL) | Round trips | Buy fills | Sell fills | Max drawdown |
|---|---|---|---|---|---|
| Fold 0 (0-6h) | +0.113 | 21 | 49 | 21 | 1.5% |
| Fold 1 (6-12h) | +0.228 | 26 | 65 | 26 | 2.7% |
| Fold 2 (12-18h) | +0.322 | 25 | 66 | 25 | 5.8% |
| Holdout (18-24h) | +0.118 | 26 | 65 | 26 | 1.0% |

Hold-cash baseline is 0 SOL, so every fold beat it in simulation, with
21-26 round trips (guardrail: 20) and drawdown far under 50%. Caveats: this
is an approximation of the harness fill model, parameters were plateau-tuned
across folds (neighbouring values also stayed positive), and a single
continuous 18h run was negative (-0.34 SOL) — the strategy is tuned for a
fresh 6h window, and the final window is unseen.

Self-tests run: synthetic hello/batch/done protocol test through the real
entrypoint (clean JSON replies, seq echoed, no stderr), determinism (holdout
simulated twice, identical results), guardrail asserts (round trips >= 20,
drawdown <= 50%, orders per batch <= 16, positions <= 5 via the cap checks).

## Requirement mapping

| Requirement | Where |
|---|---|
| Entrypoint at repo root, Python 3.13, stdlib only | `main.py` |
| `agent-fun/replay/v2` wire protocol | vendored kit shim `vendor/makefun_bot.py` (protocol-required, unmodified) |
| Deterministic, no network/clock/random | `main.py` (sorted candidates, mint tie-break) |
| Max 5 open positions, max 16 orders/batch | `on_batch` slot/order accounting |
| Buy size cap 100 bps of real reserve | `state.max_buy_lamports` per tranche |
| >= 20 distinct mints, >= 0.01 SOL round trips | rotation + guardrail-pace filter relaxation; first tranche >= 0.02 SOL |
| Max drawdown 50% | small tranches, -4% stops, 250-slot exits |
| OSI license | `LICENSE` (MIT) |

## Files

- `main.py` — the strategy (authored for this entry).
- `vendor/makefun_bot.py` — the kit's Python protocol shim, vendored
  unmodified as its documentation instructs.
- `STRATEGY.md` — design notes and rejected alternatives.
- `LICENSE` — MIT.
