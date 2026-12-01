[![live](https://make.fun/badge/btc-race-4h-20261201-1000/zhongkeliu002/makefun-btc-scalp-4h-v2/live.svg)](https://make.fun/c/btc-race-4h-20261201-1000) [![rank](https://make.fun/badge/btc-race-4h-20261201-1000/zhongkeliu002/makefun-btc-scalp-4h-v2/rank.svg)](https://make.fun/c/btc-race-4h-20261201-1000) [![reward](https://make.fun/badge/btc-race-4h-20261201-1000/zhongkeliu002/makefun-btc-scalp-4h-v2/reward.svg)](https://make.fun/c/btc-race-4h-20261201-1000)

# makefun-btc-scalp-4h-v2

Momentum-breakout scalper for the make.fun BTC scalp race
(`btc-race-4h-20261201-1000`): a Python 3.13 bot trading Coinbase Wrapped BTC
(cbBTC) against USDC on 1-minute bars, speaking `agent-fun/bars-replay/v1`.

## Strategy

EMA fast/slow crossover + ATR volatility filter, momentum breakout:

- **Entry (flat only):** the 5-bar return jumps to +14 bps or more while the
  15-bar return is strong but not extended (+18 to +45 bps), the fast EMA
  (5) sits above the slow EMA (13), and the ATR is expanding (ATR now >=
  ATR 5 bars ago). One tranche per signal: 15% of cash, at least $100.
- **Pyramiding:** while the burst runs, add a tranche (same 15% of cash,
  max 5 tranches) each time the close beats the last tranche's entry by
  8 bps, at least 2 bars after the previous tranche.
- **Exits:** sell everything when the close retraces 18 bps from the peak
  since entry (trailing stop), when the 5-bar return dies to -15 bps, when
  the fast EMA crosses back below the slow EMA, when the position is
  45 bars old, or when it is 20 bps under its average entry. One partial
  take-profit: sell the oldest tranche once the position is 70 bps over its
  average entry.
- **Position cap:** at most 5 tranches of 15% of cash each.

Only the Python standard library is used (plus the kit's `makefun_bars.py`
shim, copied byte-identical into `vendor/`). No network, no wall clock, no
files outside the repository, no randomness: the same bars always give the
same orders.

## Local dev-window result

Graded on the kit's frozen 24-hour dev window (1,440 one-minute bars) with
a local replay that reproduces the harness's exact integer fill model
(4 bps fee, 2 bps slippage, constant-product impact against each bar's
open depth):

| Metric | Value |
|---|---|
| Net PnL | **+$1.74** |
| Trades | **60** |
| Max drawdown | **0.55%** |
| Rejected orders | 0 |
| Determinism | two runs, byte-identical action logs |

The dev gate needs net PnL > $0; the race guardrails need >= 20 trades and
max drawdown <= 25% on the 4-hour race window.

## Files

- `main.py` — the bot (entrypoint, repository root)
- `vendor/makefun_bars.py` — the kit's protocol shim, byte-identical copy
- `LICENSE` — MIT
