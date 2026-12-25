# Design notes

## What the dev data said

- Forward returns after entries with real reserves >= 2 SOL were negative on
  average at every horizon (150/750/2250/7500 slots): the average coin decays.
- Chasing momentum was worst: +30% or more over 300 slots preceded steep
  dumps. Fresh coins (age < 750 slots) and near-peak entries also lost.
- The surviving family was a *quiet drift*: mild 0-10% rise over 300 slots,
  buy share >= 85%, low window volume relative to reserves, age >= 750 slots,
  real reserves >= 3 SOL, with a tight stop and a trailing exit. In
  path-dependent exit simulations this was net-positive after ~125 bps/side
  fees in both the first 18h and the last-6h holdout, while dip-buying,
  capitulation bounces, fresh-coin flow sniping, and aged-coin mean reversion
  were all net-negative.
- Re-entering the same mint after an exit was catastrophic in simulation
  (repeatedly buying a decaying coin); the bot trades each mint once.
- The per-batch size cap (1% of real reserves) binds hard: a single tranche
  is only 0.03-0.10 SOL on typical qualifying coins. Building the position in
  up to 3 tranches on successive batches roughly doubled simulated PnL
  without changing which coins were picked.

## Risk shape

Per-position worst case is bounded by the -4% stop plus gap risk on a
250-slot maximum hold; five positions of at most ~1.2 SOL each keep simulated
max drawdown at 1.0-5.8% across folds, far from the 50% guardrail. The main
risk is not drawdown but a quiet final window: the guardrail-pace relaxation
exists so the 20-mint minimum clears even then, at smaller size.

## Known approximations in validation

The local simulator approximates the harness: fees deducted from quote,
execution 2 slots after decision against latest reserves, cap checked at
execution, flatten/complete closes at curve price less fees. Batch grouping
in the real harness may differ; the bot only relies on per-batch events,
fills, account, and curve reserves from the shim, so grouping changes timing
slightly, not logic.
