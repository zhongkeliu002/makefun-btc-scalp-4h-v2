"""Momentum-breakout scalper for cbBTC on 1-minute bars (agent-fun/bars-replay/v1).

Strategy: EMA fast/slow crossover + ATR volatility filter, momentum breakout.
A burst is a short, sharp upward move: the 5-minute return jumps while the
15-minute return is strong but not yet extended, the fast EMA sits above the
slow EMA, and the ATR is expanding (volatility picking up, not fading).

  - Entry (flat only): 5-bar return >= +14 bps AND 15-bar return in
    [+18 bps, +45 bps] (strong but not chased to the top) AND fast EMA above
    slow EMA AND ATR now >= ATR 5 bars ago AND at least 2 bars since the
    last exit. One tranche per signal: 15% of cash, at least $100.
  - Pyramiding: while the burst runs, add a tranche (same 15% of cash, max
    5 tranches) each time the close beats the last tranche's entry by 8 bps,
    at least 2 bars after the previous tranche.
  - Exits: sell everything when the close retraces 18 bps from the peak
    since entry (ATR-style trailing stop), when the 5-bar return falls to
    -15 bps (momentum died), when the fast EMA crosses back below the slow
    EMA, when the position is 45 bars old, or when it is 20 bps under its
    average entry. One partial take-profit: sell the oldest tranche once the
    position is 70 bps over its average entry.
  - Position cap: at most 5 tranches of 15% of cash each (75% of cash max).

Everything is deterministic: fixed parameters, float64 indicators computed in
a fixed order, no wall clock, no environment, no randomness, no network, no
files outside the repository. The same bars always give the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy parameters (tuned on the kit's frozen 24h dev window) ---
FAST_SPAN = 5
SLOW_SPAN = 13
ATR_SPAN = 14
ENTRY_RET5_BPS = 14          # 5-bar return must reach +14 bps
ENTRY_RET15_MIN_BPS = 18     # 15-bar return must reach +18 bps
ENTRY_RET15_MAX_BPS = 45     # ... but not beyond +45 bps (never chase a top)
VOL_LOOKBACK_BARS = 5        # ATR now vs ATR this many bars ago
TRANCHE_PCT = 15             # each buy spends 15% of cash
MAX_TRANCHES = 5
PYRAMID_GAP_BPS = 8          # add a tranche 8 bps above the last one's entry
PYRAMID_MIN_BARS = 2
TRAIL_BPS = 18               # full exit on an 18 bps retrace from the peak
DEAD_RET5_BPS = -15          # full exit when the 5-bar return dies to -15 bps
MAX_HOLD_BARS = 45
HARD_SL_BPS = 20             # full exit 20 bps under the average entry
TP1_BPS = 70                 # partial exit: oldest tranche at +70 bps
COOLDOWN_BARS = 2            # no decisions for 2 bars after any sell fills
MAX_SLIPPAGE_BPS = 100       # 1% past the latest close


class Ema:
    """One EMA over closes: seeded as the mean of its first span of closes."""

    def __init__(self, span):
        self.span = span
        self.warm = []
        self.value = None

    def step(self, close):
        if self.value is not None:
            self.value += (2.0 / (self.span + 1)) * (close - self.value)
            return
        self.warm.append(close)
        if len(self.warm) == self.span:
            self.value = sum(self.warm) / self.span


class Trader:
    def __init__(self):
        self.fast = Ema(FAST_SPAN)
        self.slow = Ema(SLOW_SPAN)
        self.prev_gap = None
        self.closes = []          # closes in USD, one per bar seen
        self.atr_values = []      # ATR per bar, aligned with closes
        self._atr = None
        self._tr_list = []        # true ranges, for seeding the ATR
        self._prev_close = None
        self.tranches = []        # [qty (int, qty_scale 8), entry price (USD float)]
        self.peak = 0.0           # highest close since the first tranche filled
        self.hold_bars = 0
        self.last_exit_bar = -10 ** 9
        self.last_tranche_bar = -10 ** 9
        self.tp_done = False

    # -- indicator updates -------------------------------------------------
    def _push_bar(self, bar):
        close = int(bar["c"]) / 100000.0
        high = int(bar["h"]) / 100000.0
        low = int(bar["l"]) / 100000.0
        self.fast.step(close)
        self.slow.step(close)
        if self._prev_close is not None:
            tr = max(high - low, abs(high - self._prev_close), abs(low - self._prev_close))
            self._tr_list.append(tr)
            if self._atr is None:
                # Seed the ATR as the mean of its first span of true ranges.
                if len(self._tr_list) >= ATR_SPAN:
                    self._atr = sum(self._tr_list[:ATR_SPAN]) / ATR_SPAN
            else:
                self._atr = (self._atr * (ATR_SPAN - 1) + tr) / ATR_SPAN
        self.atr_values.append(self._atr)
        self._prev_close = close
        self.closes.append(close)

    # -- fills --------------------------------------------------------------
    def _apply_fills(self, state, batch):
        bar = batch["bars"][0] if batch["bars"] else None
        fill_open = int(bar["o"]) / 100000.0 if bar is not None else 0.0
        for fill in batch["fills"]:
            if fill["status"] != "filled" or fill["symbol"] != SYMBOL:
                continue
            if fill["side"] == "buy":
                qty = int(fill["qty"])
                price = int(fill["price"]) / 100000.0
                self.tranches.append([qty, price])
                self.peak = max(self.peak, fill_open)
                self.hold_bars = 0
                self.last_tranche_bar = state.seq
                self.tp_done = False
            else:
                qty = int(fill["qty"])
                if fill["client_id"].startswith("tp"):
                    self.tp_done = True
                    self._remove_qty(qty)
                else:
                    self.tranches = []
                    self.peak = 0.0
                self.last_exit_bar = state.seq

    def _remove_qty(self, qty):
        """Take qty out of the tranches, oldest first."""
        left = qty
        while left > 0 and self.tranches:
            take = min(left, self.tranches[0][0])
            self.tranches[0][0] -= take
            left -= take
            if self.tranches[0][0] <= 0:
                self.tranches.pop(0)

    # -- decisions ----------------------------------------------------------
    def decide(self, state, batch):
        self._apply_fills(state, batch)
        if not batch["bars"]:
            return []
        bar = batch["bars"][0]
        if bar["symbol"] != SYMBOL:
            return []
        self._push_bar(bar)
        if state.warming_up:
            return []
        if self.fast.value is None or self.slow.value is None:
            return []
        if state.seq - self.last_exit_bar < COOLDOWN_BARS:
            return []

        closes = self.closes
        n = len(closes)
        close = closes[-1]
        gap = self.fast.value - self.slow.value
        prev_gap = self.prev_gap
        self.prev_gap = gap
        atr_now = self.atr_values[-1]
        atr_back = self.atr_values[-1 - VOL_LOOKBACK_BARS] if n > VOL_LOOKBACK_BARS else None

        def ret_bars(k):
            if n <= k:
                return 0.0
            return (close / closes[-1 - k] - 1.0) * 10000.0

        ret5 = ret_bars(5)
        ret15 = ret_bars(15)

        held = state.positions.get(SYMBOL)
        holding = held is not None and held.qty > 0
        if not holding:
            self.tranches = []
            if self._burst_signal(gap, ret5, ret15, atr_now, atr_back):
                return [self._buy_order(state)]
            return []

        # Holding: update peak and hold time, then check exits.
        self.hold_bars += 1
        if close > self.peak:
            self.peak = close
        avg_entry = sum(q * px for q, px in self.tranches) / sum(q for q, _ in self.tranches)
        retrace_bps = (self.peak - close) / self.peak * 10000.0 if self.peak > 0 else 0.0
        gain_bps = (close - avg_entry) / avg_entry * 10000.0
        cross_down = prev_gap is not None and gap < 0 and prev_gap >= 0
        momentum_dead = ret5 <= DEAD_RET5_BPS
        exit_now = (
            retrace_bps >= TRAIL_BPS
            or momentum_dead
            or cross_down
            or self.hold_bars >= MAX_HOLD_BARS
            or gain_bps <= -HARD_SL_BPS
        )
        if exit_now:
            return [self._sell_order(state, held.qty, "ex")]
        if gain_bps >= TP1_BPS and not self.tp_done and len(self.tranches) > 1:
            return [self._sell_order(state, self.tranches[0][0], "tp")]
        if (
            len(self.tranches) < MAX_TRANCHES
            and state.seq - self.last_tranche_bar >= PYRAMID_MIN_BARS
            and close > self.tranches[-1][1] * (1.0 + PYRAMID_GAP_BPS / 10000.0)
        ):
            return [self._buy_order(state)]
        return []

    def _burst_signal(self, gap, ret5, ret15, atr_now, atr_back):
        """True when a fresh upward burst is confirmed: the 5-bar return has
        jumped, the 15-bar return is strong but not extended, the fast EMA
        leads the slow one, and volatility is expanding, not fading."""
        if gap <= 0:
            return False
        if ret5 < ENTRY_RET5_BPS:
            return False
        if not ENTRY_RET15_MIN_BPS <= ret15 <= ENTRY_RET15_MAX_BPS:
            return False
        if atr_now is None or atr_back is None:
            return False
        return atr_now >= atr_back

    # -- order builders ------------------------------------------------------
    def _tranche_amount(self, state):
        """Quote units one tranche may spend: 15% of cash, never under the
        minimum notional and never over the cash on hand. Zero means no buy."""
        amount = state.cash * TRANCHE_PCT // 100
        min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        if amount < min_notional:
            return 0
        if amount > state.cash:
            amount = state.cash
        return amount

    def _buy_order(self, state):
        amount = self._tranche_amount(state)
        if amount <= 0:
            return None
        return {
            "side": "buy",
            "client_id": "b%d" % state.seq,
            "symbol": SYMBOL,
            "notional_quote_units": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell_order(self, state, qty, tag):
        return {
            "side": "sell",
            "client_id": "%s%d" % (tag, state.seq),
            "symbol": SYMBOL,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }


def on_batch(state, batch):
    trader = state.__dict__.setdefault("_trader", Trader())
    orders = trader.decide(state, batch)
    return [o for o in orders if o is not None]


makefun_bars.run(on_batch)
