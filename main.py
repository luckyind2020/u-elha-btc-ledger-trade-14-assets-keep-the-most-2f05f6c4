#!/usr/bin/env python3
"""BTC Ledger bot — make.fun btc-ledger/v1.

Reads 15-minute candles of ETH, SOL and RAY quoted in BTC (integer pBTC
strings) on stdin, one JSON object per line, and answers each line with
exactly one decision line before the next line arrives.

Strategy (see STRATEGY.md for the full reasoning):
  * Trend-following on the asset/BTC ratio: fast EMA(12) vs slow EMA(32)
    plus an 8-step momentum filter. Only confirmed uptrends are bought.
  * Small, selective exposure: 30% of total holdings per buy (40% on a
    very strong signal), at most 40% of holdings in any one asset, and a
    4-step cooldown between buys of the same asset. Every trade pays a
    0.3% fee, so overtrading is a guaranteed bleed.
  * Fast exits protect the score (final BTC x (1 - worst drawdown)):
    EMA cross-down, a 3.5% trailing stop off the peak close since entry,
    or a 5% hard stop below the entry close.
  * The last 12 steps exit everything to BTC, freezing value before the
    forced closing sale and avoiding orders that can never fill.
  * A private mirror of the house engine (balance, positions, pending
    fills) keeps every decision in exact integer arithmetic, so the bot
    never asks for more than it holds and never double-queues an asset.

Deterministic: no randomness, no clock, no network, stdlib only.
"""

import json
import sys

SCALE = 10 ** 12
START_PBTC = 10 ** 12  # 1 BTC of paper money
FEE_NUM = 9970
FEE_DEN = 10000

ASSETS = ("ETH", "SOL", "RAY")
TOTAL_STEPS = 288  # the window the rules replay: 288 fifteen-minute steps

# --- strategy constants (tuned on the kit's practice window, Dec 1-4) ---
WARMUP = 33            # closes needed before the first trade
FAST_LEN = 12          # fast EMA length (steps)
SLOW_LEN = 32          # slow EMA length (steps)
FAST_WIN = 36          # closes kept for the fast EMA
SLOW_WIN = 64          # closes kept for the slow EMA
MOM_LB = 8             # momentum lookback (steps)
MOM_THR = 0.02         # 8-step momentum needed to buy
STRONG_MOM = 0.025     # momentum for the larger size
STRONG_SPREAD = 0.015  # fast/slow spread for the larger size
BASE_PCT = 30          # buy size, percent of total holdings
STRONG_PCT = 40        # buy size on a very strong signal
MAX_POS_PCT = 0.40     # cap on one asset's share of total holdings
COOLDOWN = 4           # steps between buys of the same asset
TRAIL = 0.035          # trailing stop, fraction below peak close since entry
HARD_STOP = 0.05       # hard stop, fraction below entry close
END_EXIT_STEPS = 12    # steps before the end where everything exits to BTC


def value_pbtc(qty, price):
    """Value of qty (1e-12 units) at price (pBTC per whole unit)."""
    return qty * price // SCALE


def ema(closes, length):
    """Plain exponential moving average over the given closes."""
    k = 2.0 / (length + 1)
    acc = float(closes[0])
    for c in closes[1:]:
        acc += k * (float(c) - acc)
    return acc


class Bot:
    def __init__(self):
        self.balance = START_PBTC
        self.pos = {a: 0 for a in ASSETS}
        self.pending = []  # (asset, "buy"/"sell", spend_or_qty)
        self.closes = {a: [] for a in ASSETS}
        self.last_close = {}
        self.last_t = {}
        self.peak_close = {a: 0 for a in ASSETS}
        self.entry_close = {a: None for a in ASSETS}
        self.last_buy_step = {a: -10 ** 9 for a in ASSETS}
        self.step_index = -1
        self.current_t = None

    # -- engine mirror -------------------------------------------------
    def equity(self):
        total = self.balance
        for a in ASSETS:
            price = self.last_close.get(a)
            if price is not None:
                total += value_pbtc(self.pos[a], price)
        return total

    def apply_fills(self, asset, open_price):
        """Apply this asset's pending orders at the new candle's open."""
        if open_price <= 0:
            # A zero open cannot price a fill; leave orders pending rather
            # than crashing on a division by zero.
            return
        remaining = []
        for (a, kind, amount) in self.pending:
            if a != asset:
                remaining.append((a, kind, amount))
                continue
            if kind == "buy":
                spend = amount
                if spend > self.balance:
                    continue
                qty = (spend * FEE_NUM // FEE_DEN) * SCALE // open_price
                if qty <= 0:
                    continue
                self.balance -= spend
                self.pos[asset] += qty
            else:  # sell
                qty = amount if amount < self.pos[asset] else self.pos[asset]
                if qty <= 0:
                    continue
                self.pos[asset] -= qty
                self.balance += value_pbtc(qty, open_price) * FEE_NUM // FEE_DEN
        self.pending = remaining

    def has_pending(self, asset):
        return any(a == asset for (a, _k, _v) in self.pending)

    # -- decision ------------------------------------------------------
    def decide(self, asset, close):
        hist = self.closes[asset]
        n = len(hist)
        if n < WARMUP:
            return {"action": "hold"}
        if close > self.peak_close[asset]:
            self.peak_close[asset] = close

        step = self.step_index
        steps_left = TOTAL_STEPS - 1 - step

        # End-game: convert everything to BTC before the forced sale.
        if steps_left < END_EXIT_STEPS:
            if self.pos[asset] > 0 and not self.has_pending(asset):
                self.entry_close[asset] = None
                return self._sell(asset, 100)
            return {"action": "hold"}

        fast = ema(hist[-FAST_WIN:], FAST_LEN)
        slow = ema(hist[-SLOW_WIN:], SLOW_LEN)
        momentum = close / hist[-1 - MOM_LB] - 1.0

        # Exits come first: protect the score from drawdown.
        if self.pos[asset] > 0:
            trailing = close < self.peak_close[asset] * (1.0 - TRAIL)
            hard = (
                self.entry_close[asset] is not None
                and close < self.entry_close[asset] * (1.0 - HARD_STOP)
            )
            cross_down = fast < slow and momentum < 0
            if trailing or hard or cross_down:
                self.entry_close[asset] = None
                return self._sell(asset, 100)
            return {"action": "hold"}

        # Entries: confirmed uptrend only, sized small, with a cooldown.
        if step - self.last_buy_step[asset] < COOLDOWN:
            return {"action": "hold"}
        total = self.equity()
        if total <= 0:
            return {"action": "hold"}
        pos_value = value_pbtc(self.pos[asset], close)
        if pos_value / total >= MAX_POS_PCT:
            return {"action": "hold"}
        if fast > slow and momentum > MOM_THR:
            strong = momentum > STRONG_MOM and fast > slow * (1.0 + STRONG_SPREAD)
            pct = STRONG_PCT if strong else BASE_PCT
            pending_spend = sum(
                amt for (_a, kind, amt) in self.pending if kind == "buy"
            )
            spend = total * pct // 100
            if spend > self.balance - pending_spend:
                return {"action": "hold"}
            self.last_buy_step[asset] = step
            self.entry_close[asset] = close
            self.peak_close[asset] = close
            self.pending.append((asset, "buy", spend))
            return {"action": "buy", "pct": pct}
        return {"action": "hold"}

    def _sell(self, asset, pct):
        total = self.equity()
        close = self.last_close[asset]
        if close <= 0:
            # A zero close cannot price a sale; hold instead of crashing.
            return {"action": "hold"}
        amount = (total * pct // 100) * SCALE // close
        if amount <= 0 or self.pos[asset] <= 0:
            return {"action": "hold"}
        self.pending.append((asset, "sell", amount))
        return {"action": "sell", "pct": pct}

    # -- main loop -----------------------------------------------------
    def run(self):
        out = sys.stdout
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                asset = msg["asset"]
                t = int(msg["t"])
                open_price = int(msg["open"])
                close = int(msg["close"])
            except (KeyError, TypeError, ValueError):
                out.write('{"action":"hold"}\n')
                out.flush()
                continue
            if asset not in ASSETS:
                out.write('{"action":"hold"}\n')
                out.flush()
                continue
            if self.current_t is None or t != self.current_t:
                self.current_t = t
                self.step_index += 1
            if self.last_t.get(asset) is not None and t > self.last_t[asset]:
                self.apply_fills(asset, open_price)
            self.last_t[asset] = t
            self.last_close[asset] = close
            self.closes[asset].append(close)
            decision = self.decide(asset, close)
            out.write(json.dumps(decision, separators=(",", ":")) + "\n")
            out.flush()


def main():
    Bot().run()


if __name__ == "__main__":
    main()
