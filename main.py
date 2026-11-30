"""Dip-core + clock/ladder scalp bot for the BTC 1-minute scalp race.

Strategy (long only, one asset, fully deterministic, no clock, no network):
  * CORE: when the 15-bar return falls below -50 bps, buy up to $1,000 of
    cbBTC and ride it to +200 bps take-profit or -150 bps stop-loss. This is
    the profit engine: it buys sharp intraday dips and holds through the
    V-shaped recovery instead of chopping in and out of noise.
  * CLOCK layer: every 8 bars, if the 8-bar return is negative and the
    30-bar return is above -30 bps, buy one $100 slice (at most 2 open);
    sell a clock slice when the average clock-slice price is +10 bps in
    profit, or cut it at -15 bps. This keeps the bot trading often enough
    to clear the 20-trade guardrail even in quiet 4-hour windows.
  * LADDER layer: buy $100 slices on -6 bps dips from the last slice price
    (only when the 30-bar return is above -60 bps), sell a slice at +10 bps
    above the average slice price; plus a scheduled slice every 12 bars
    without a trade when the price sits below the running high. At most 8
    slices open across the clock and ladder layers.
  * At most one order per bar; every buy is at least $100; every sell is
    about $102 worth unless it empties the position.

All thresholds are compared in exact integer basis points against the bar
closes, so two runs on the same bars produce identical orders.

Determinism note: the bot keeps no state other than the bar closes and the
small lists below; it never reads the wall clock, the environment, the
network, or any randomness. The close history is trimmed to the most recent
256 bars because every lookback the strategy uses is at most 30 bars, so
trimming cannot change any decision — it only bounds memory.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = None  # set from hello: the single universe symbol

# Amounts in quote units (USDC, 6 decimals): $1 = 1_000_000.
START_QUOTE = 1_000_000_000
SLICE_QUOTE = 100_000_000        # $100 per slice
SELL_TARGET_QUOTE = 102_000_000  # sell about $102 worth per slice
MAX_SLIPPAGE_BPS = 300

# Thresholds in basis points (1 bp = 0.01%).
CORE_DIP_N = 15
CORE_DIP_BPS = 50        # buy the core when the 15-bar return < -50 bps
CORE_TP_BPS = 200        # take profit at +200 bps from the core entry
CORE_SL_BPS = 150        # stop loss at -150 bps from the core entry
CLOCK_EVERY = 7
CLOCK_N = 7
CLOCK_SLICES_MAX = 2
CLOCK_GUARD_BPS = -30    # skip clock buys in a hard downtrend
CLOCK_TP_BPS = 10
CLOCK_STOP_BPS = 15
LADDER_DOWN_BPS = 6
LADDER_UP_BPS = 10
LADDER_GUARD_BPS = -60
LADDER_SCHED_BARS = 12
SLICES_MAX = 8


class Bot:
    """Per-run state. Nothing here reads the wall clock or any randomness."""

    def __init__(self):
        self.closes = []        # integer closes, one per batch, in price units
        self.slices = []        # ladder slice buy prices (ints)
        self.clock_slices = []  # clock slice buy prices (ints)
        self.core_px = None     # core entry price (int) or None
        self.ref = None         # running high while flat (int)
        self.last_trade = -10 ** 9

    def ret_bps(self, n):
        """Return over the last n bars in basis points, as an exact float-free
        comparison helper: returns (num, den) with return = num / den, where
        den is the close n bars back. Callers compare with integer math."""
        i = len(self.closes) - 1
        if i < n:
            return None
        return self.closes[i] - self.closes[i - n], self.closes[i - n]

    def ret_lt_bps(self, n, bps):
        """True when the n-bar return is below bps (bps may be negative)."""
        r = self.ret_bps(n)
        if r is None:
            return False
        num, den = r
        # return < bps / 10000  <=>  num * 10000 < den * bps
        return num * 10000 < den * bps

    def ret_gt_bps(self, n, bps):
        """True when the n-bar return is above bps (bps may be negative)."""
        r = self.ret_bps(n)
        if r is None:
            return True  # not enough history: treat as no downtrend
        num, den = r
        return num * 10000 > den * bps

    def sell_slice_qty(self, state, symbol):
        """Quantity of the position worth about $102, or the whole position
        when it is worth no more than that (an emptying sell)."""
        holding = state.positions.get(symbol)
        if holding is None or holding.qty <= 0:
            return 0
        pos_val = state.value(symbol, holding.qty)
        if pos_val <= SELL_TARGET_QUOTE:
            return holding.qty
        qty = holding.qty * SELL_TARGET_QUOTE // pos_val
        if qty <= 0:
            return holding.qty
        return qty if qty < holding.qty else holding.qty

    def on_batch(self, state, batch):
        global SYMBOL
        symbol = SYMBOL
        price = state.close(symbol)
        if price is None:
            return []
        if state.warming_up:
            self.closes.append(price)
            return []
        self.closes.append(price)
        if len(self.closes) > 256:
            del self.closes[:-256]
        i = state.seq
        holding = state.positions.get(symbol)
        qty = holding.qty if holding is not None else 0
        pos_val = state.value(symbol, qty) if qty > 0 else 0

        if self.ref is None:
            self.ref = price

        # A core whose position vanished (a rejected fill) is no core at all.
        if self.core_px is not None and qty <= 0:
            self.core_px = None

        # 1. Core exit: take profit or stop loss, selling everything.
        if self.core_px is not None and qty > 0:
            if price * 10000 >= self.core_px * (10000 + CORE_TP_BPS):
                return self._flatten(state, symbol, i)
            if price * 10000 <= self.core_px * (10000 - CORE_SL_BPS):
                return self._flatten(state, symbol, i)

        # 2. Core entry: sharp 15-bar dip, top the position up to $1,000.
        if self.core_px is None and self.ret_lt_bps(CORE_DIP_N, -CORE_DIP_BPS):
            room = START_QUOTE - pos_val
            spend = state.cash if state.cash < room else room
            if spend >= SLICE_QUOTE:
                self.core_px = price
                self.last_trade = i
                return [self._buy(symbol, spend)]

        # 3. Clock layer (no core): scheduled dip buys and take-profits.
        if self.core_px is None and CLOCK_EVERY and i >= CLOCK_N and i % CLOCK_EVERY == 0:
            if (self.ret_lt_bps(CLOCK_N, 0)
                    and self.ret_gt_bps(30, CLOCK_GUARD_BPS)
                    and len(self.clock_slices) < CLOCK_SLICES_MAX
                    and state.cash >= SLICE_QUOTE):
                self.clock_slices.append(price)
                self.last_trade = i
                return [self._buy(symbol, SLICE_QUOTE)]
            if self.clock_slices:
                avg_num = sum(self.clock_slices)
                avg_den = len(self.clock_slices)
                # price >= avg * (1 + 10 bps)
                if price * avg_den * 10000 >= avg_num * (10000 + CLOCK_TP_BPS):
                    self.clock_slices.pop(0)
                    return self._sell_slice(state, symbol, i)

        # 4. Clock slice stop: cut the oldest clock slice 15 bps underwater.
        if self.core_px is None and self.clock_slices and qty > 0:
            if price * 10000 <= self.clock_slices[0] * (10000 - CLOCK_STOP_BPS):
                self.clock_slices.pop(0)
                return self._sell_slice(state, symbol, i)

        # 5. Ladder sell: a slice 10 bps above the average slice price.
        if self.slices and qty > 0:
            avg_num = sum(self.slices)
            avg_den = len(self.slices)
            if price * avg_den * 10000 >= avg_num * (10000 + LADDER_UP_BPS):
                self.slices.pop(0)
                return self._sell_slice(state, symbol, i)

        # 6. Ladder buy: dip from the last slice price, or a scheduled slice.
        if len(self.slices) + len(self.clock_slices) < SLICES_MAX and state.cash >= SLICE_QUOTE:
            ref = self.slices[-1] if self.slices else self.ref
            dip_fire = (self.ret_gt_bps(30, LADDER_GUARD_BPS)
                        and price * 10000 <= ref * (10000 - LADDER_DOWN_BPS))
            sched_fire = (i - self.last_trade >= LADDER_SCHED_BARS
                          and not self.slices and price <= self.ref)
            sched_fire2 = (i - self.last_trade >= LADDER_SCHED_BARS
                           and self.slices
                           and price * 10000 <= self.slices[-1] * (10000 - LADDER_DOWN_BPS // 2))
            if dip_fire or sched_fire or sched_fire2:
                self.slices.append(price)
                self.last_trade = i
                return [self._buy(symbol, SLICE_QUOTE)]
            if not self.slices and price > self.ref:
                self.ref = price
        return []

    def _flatten(self, state, symbol, i):
        self.core_px = None
        self.slices = []
        self.clock_slices = []
        self.last_trade = i
        holding = state.positions.get(symbol)
        if holding is None or holding.qty <= 0:
            return []
        return [{"side": "sell", "symbol": symbol, "qty": holding.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    def _sell_slice(self, state, symbol, i):
        qty = self.sell_slice_qty(state, symbol)
        self.last_trade = i
        if qty <= 0:
            return []
        return [{"side": "sell", "symbol": symbol, "qty": qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    @staticmethod
    def _buy(symbol, notional_quote_units):
        return {"side": "buy", "symbol": symbol,
                "notional_quote_units": int(notional_quote_units),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}


def on_hello(state):
    global SYMBOL
    SYMBOL = state.hello["symbols"][0]["symbol"]


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=on_hello)


if __name__ == "__main__":
    main()
