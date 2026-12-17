# Pump.fun 6H Paper Sprint (Dec 17) bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/Kroco365/pump-fun-6h-paper-sprint-dec17/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/Kroco365/pump-fun-6h-paper-sprint-dec17/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

Deterministic paper-trading bot for make.fun's `pumpfun-replay` harness
(`agent-fun/replay/v2`, entrypoint `main.py`, Python 3.13, stdlib only).
Paper money only; nothing is traded for real.

## Strategy

Two tiers share one slot-by-slot view of the bonding curves:

- **Breakout tier** — buys only coins that are already up at least 30% over
  a 300-slot window on fresh, broad-based net buying (net flow at least 20%
  of real reserves, no single buyer over 25% of buy volume, price at least
  1.5x creation, near its peak). Sized at 0.8% of real reserves, capped at
  0.20 SOL, so orders stay under the 1%-of-real-reserves cap even after the
  two-slot fill delay.
- **Scout tier** — looser momentum filters at 0.012 SOL per trade, keeping
  the round-trip count healthy while reserving a slot for breakouts.

Exits are take-profit (+25% / +15%), stop-loss (-8% / -20%), a trailing stop
after a +10% run (breakout tier), flow reversal, inactivity, and a max hold.
Sell orders are sized so their gross value stays under the reserve cap,
because oversized orders are rejected whole rather than capped.

The bot is fully deterministic: no randomness, no wall clock, no network,
and no reads outside stdin. Identical input produces byte-identical orders.

## Local result

Dev window, `grade-local --driver process`: net PnL **+0.312 SOL**,
132 round trips over 105 coins, max drawdown 1.77%, guardrails met,
two executions reproduced byte for byte.
