"""Harbour Bell: deterministic hourly Solana strategy for bars-replay/v1.

Idea in one line: stay mostly invested so a rising tape is not missed,
but let a broad, volatility-aware regime gauge pull exposure down much
faster than it is allowed to climb back.  Ranking is net PnL over a
72-hour forward window and a prize needs beating buy-and-hold, so the
bot's edge must come from dodging broad drawdowns and tilting toward
the stronger, calmer names -- not from sitting in cash.

Rules (stdlib only, no clock, no randomness):
  * Seed 9% of equity in each symbol on the first tradable bar (63%
    invested): enough participation for a rising tape, dry powder left
    to buy a dip instead of being fully exposed to the first move.
  * Every 12 bars, recompute a target exposure from the median 12-bar
    return across symbols, market breadth, and median hourly
    volatility.  Negative medians cut exposure with a steep slope
    (28x); positive medians restore it gently (14x).  Exposure is
    clamped to [25%, 97%] and scaled down when volatility is elevated.
  * Inside the budget, weights start equal and tilt mildly by a trend
    score (fast/slow EMA gap plus 6-bar return) divided by recent
    volatility, capped at 23% per symbol and floored so no name is
    whipsawed to zero by noise.
  * A 4%-of-equity no-trade band suppresses churn.  Sells are sent
    first; the matching buys are queued verbatim and sent next bar,
    because sell proceeds cannot fund same-reply buys.
  * Per-name stop: down 6% versus cost with a negative trend exits the
    name and cools it down for 10 bars.
  * If trading has been too quiet by bar 40, the band narrows so the
    >=8-trade guardrail is cleared comfortably.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

SEED_WEIGHT = 0.09
REBALANCE_EVERY = 12
MIN_EXPOSURE = 0.25
MAX_EXPOSURE = 0.97
MAX_WEIGHT = 0.23
MIN_WEIGHT_SHARE = 0.45  # floor as a share of the equal weight
BAND = 0.04
STOP_LOSS = -0.06
COOLDOWN_BARS = 10
SLIPPAGE_CAP_BPS = 300
MIN_NOTIONAL = 1_000_000  # quote units (1 USDC)


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return 0.5 * (ordered[mid - 1] + ordered[mid])


class HarbourBell:
    def __init__(self):
        self.history = {}       # symbol -> [close, ...] as floats (scaled)
        self.ema_fast = {}
        self.ema_slow = {}
        self.cooldown_until = {}
        self.pending_buys = []  # verbatim buy orders queued behind sells
        self.orders_sent = 0
        self.seeded = False

    # -- indicators ---------------------------------------------------
    def _observe(self, state):
        for symbol in state.symbols:
            close = state.close(symbol)
            if close is None:
                continue
            price = float(close)
            hist = self.history.setdefault(symbol, [])
            if hist and hist[-1] == price and len(hist) > state.seq:
                continue
            hist.append(price)
            for store, span in ((self.ema_fast, 4), (self.ema_slow, 12)):
                alpha = 2.0 / (span + 1.0)
                prev = store.get(symbol)
                store[symbol] = price if prev is None else prev + alpha * (price - prev)

    def _ret(self, symbol, bars):
        hist = self.history.get(symbol, [])
        if len(hist) <= bars or hist[-1 - bars] <= 0:
            return 0.0
        return hist[-1] / hist[-1 - bars] - 1.0

    def _vol(self, symbol, bars=12):
        hist = self.history.get(symbol, [])
        rets = []
        for i in range(max(1, len(hist) - bars), len(hist)):
            if hist[i - 1] > 0:
                rets.append(math.log(hist[i] / hist[i - 1]))
        if len(rets) < 3:
            return 0.01
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.0015)

    def _trend(self, symbol):
        fast = self.ema_fast.get(symbol)
        slow = self.ema_slow.get(symbol)
        gap = 0.0
        if fast and slow:
            gap = fast / slow - 1.0
        return gap + 0.5 * self._ret(symbol, 6)

    # -- target weights -------------------------------------------------
    def _targets(self, state):
        symbols = [s for s in sorted(state.symbols) if state.close(s) is not None]
        if not symbols:
            return {}
        med8 = _median([self._ret(s, 12) for s in symbols])
        breadth = sum(1 for s in symbols if self._ret(s, 12) > 0) / len(symbols)
        med_vol = _median([self._vol(s) for s in symbols])

        # Asymmetric regime gauge: fall fast, climb back slowly.
        exposure = 0.74 + 14.0 * max(0.0, med8) + 28.0 * min(0.0, med8)
        exposure += 0.20 * (breadth - 0.5)
        if med_vol > 0.015:
            exposure *= max(0.65, 0.015 / med_vol)
        exposure = _clamp(exposure, MIN_EXPOSURE, MAX_EXPOSURE)

        equal = exposure / len(symbols)
        raw = {}
        for s in symbols:
            if state.seq < self.cooldown_until.get(s, -1):
                raw[s] = 0.0
                continue
            score = self._trend(s) / (self._vol(s) * 20.0)
            raw[s] = max(MIN_WEIGHT_SHARE, 1.0 + _clamp(score, -0.30, 0.40))
        total = sum(raw.values())
        if total <= 0:
            return {s: 0.0 for s in symbols}
        targets = {}
        for s in symbols:
            targets[s] = min(MAX_WEIGHT, exposure * raw[s] / total)
        # Hand any cap overflow back to uncapped names, once, in order.
        overflow = exposure - sum(targets.values())
        if overflow > 0.001:
            room = [s for s in symbols if 0 < targets[s] < MAX_WEIGHT]
            if room:
                add = overflow / len(room)
                for s in room:
                    targets[s] = min(MAX_WEIGHT, targets[s] + add)
        return targets

    # -- order construction ---------------------------------------------
    def _sell_order(self, state, symbol, value_to_sell):
        pos = state.positions.get(symbol)
        if pos is None or pos.qty <= 0:
            return None
        held_value = state.value(symbol, pos.qty)
        if held_value <= 0:
            return None
        frac = _clamp(value_to_sell / held_value, 0.0, 1.0)
        qty = int(pos.qty * frac)
        if qty <= 0 or state.value(symbol, qty) < MIN_NOTIONAL:
            return None
        return {"side": "sell", "symbol": symbol, "qty": qty,
                "max_slippage_bps": SLIPPAGE_CAP_BPS}

    def _buy_order(self, symbol, notional):
        notional = int(notional)
        if notional < MIN_NOTIONAL:
            return None
        return {"side": "buy", "symbol": symbol,
                "notional_quote_units": notional,
                "max_slippage_bps": SLIPPAGE_CAP_BPS}

    def on_batch(self, state, batch):
        self._observe(state)
        if state.warming_up:
            return []
        equity = max(state.equity, 1)

        # Queued buys go out verbatim, trimmed only to available cash.
        if self.pending_buys:
            orders, cash = [], state.cash
            for order in self.pending_buys:
                spend = min(order["notional_quote_units"], int(cash * 0.995))
                trimmed = self._buy_order(order["symbol"], spend)
                if trimmed:
                    orders.append(trimmed)
                    cash -= spend
            self.pending_buys = []
            self.orders_sent += len(orders)
            return orders[:16]

        # Seed: near-full participation from bar one.
        if not self.seeded:
            self.seeded = True
            orders = []
            for symbol in sorted(state.symbols):
                if state.close(symbol) is None:
                    continue
                order = self._buy_order(symbol, equity * SEED_WEIGHT)
                if order:
                    orders.append(order)
            self.orders_sent += len(orders)
            return orders[:16]

        # Stops are checked every bar, independent of the rebalance clock.
        stops = []
        for symbol in sorted(state.positions):
            pos = state.positions[symbol]
            if pos.cost <= 0:
                continue
            held = state.value(symbol, pos.qty)
            if held / pos.cost - 1.0 <= STOP_LOSS and self._trend(symbol) < 0:
                order = self._sell_order(state, symbol, held)
                if order:
                    stops.append(order)
                    self.cooldown_until[symbol] = state.seq + COOLDOWN_BARS
        if stops:
            self.orders_sent += len(stops)
            return stops[:16]

        if state.seq % REBALANCE_EVERY != 0:
            return []

        band = BAND if not (state.seq >= 40 and self.orders_sent < 14) else 0.012
        targets = self._targets(state)
        sells, buys = [], []
        for symbol in sorted(targets):
            pos = state.positions.get(symbol)
            held = state.value(symbol, pos.qty) if pos else 0
            delta = targets[symbol] * equity - held
            if abs(delta) < band * equity:
                continue
            if delta < 0:
                order = self._sell_order(state, symbol, -delta)
                if order:
                    sells.append(order)
            else:
                order = self._buy_order(symbol, delta)
                if order:
                    buys.append(order)
        if sells:
            # Buys wait one bar for the sell proceeds, exactly as decided.
            self.pending_buys = buys
            self.orders_sent += len(sells)
            return sells[:16]
        cash = state.cash
        affordable = []
        for order in buys:
            spend = min(order["notional_quote_units"], int(cash * 0.995))
            trimmed = self._buy_order(order["symbol"], spend)
            if trimmed:
                affordable.append(trimmed)
                cash -= spend
        self.orders_sent += len(affordable)
        return affordable[:16]


_BOT = HarbourBell()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
