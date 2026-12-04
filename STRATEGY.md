# BTC Ledger — Strategy

## The scoring reality

The score is `final BTC × (1 − worst drawdown)`. A 10% drawdown costs 10% of
the score no matter how well the bot recovers afterwards, and every trade
pays a 0.3% fee. So the strategy is built around **selectivity and fast
exits**, not around trading often: a bot that holds keeps 1.000 BTC, and any
trade has to earn back its fee *and* its drawdown risk.

## Entries — confirmed uptrends only

For each of ETH, SOL and RAY (quoted in BTC) the bot tracks the close
series and enters only when **all** of these hold:

- fast EMA(12) above slow EMA(32) — the short trend beats the long trend;
- 8-step momentum above +2% — the move is real, not noise;
- at least 33 closes of warm-up, so the EMAs mean something.

Size is 30% of total holdings per buy (40% when momentum is above +2.5%
*and* the fast/slow spread is above +1.5%), capped at 40% of holdings in
any single asset, with a 4-step cooldown between buys of the same asset.
That keeps at most ~60–70% of the book in alts even in a broad rally, so
a correlated alt sell-off cannot carve a deep drawdown into the score.

## Exits — protect the score first

A position is closed in full (`sell 100%`) on the first of:

- fast EMA crossing back below slow EMA while momentum is negative;
- a **3.5% trailing stop** below the highest close since entry;
- a **5% hard stop** below the entry close.

Exits are checked before entries on every line, so a position never
overstays a reversal.

## End-game

In the last 12 steps every position is sold back to BTC. That freezes
value before the forced closing sale, avoids orders that can never fill
(the last step's orders do not fill), and removes last-day crash risk
from the final BTC.

## Bookkeeping

The bot mirrors the house engine in exact integer arithmetic (pBTC):
balance, positions, and pending fills. A buy is only queued when its spend
fits the BTC balance after pending buys; a second order for an asset with
a pending order is never queued. Fills are applied at the next candle's
open, exactly as the engine does. This mirror is what keeps sizing and
exposure honest — the bot never asks for more than it holds.

## What it does not do

- No martingale, no averaging down, no revenge entries after a stop-out.
- No leverage, no shorting (the harness has no short side).
- No randomness, no clock, no network: two runs on the same candles
  produce byte-identical decision logs.

## Practice-window result

On the kit's practice window (Dec 1–4, 2026, 288 steps): final
1.0670 BTC, worst drawdown 1.68%, score **1.0491 BTC**, 8 trades
(4 buys, 4 sells). The first half of the window was choppy and the bot
stayed nearly flat there (score 0.9958, 2 trades); the second half
trended and it captured it (score 1.0499, 6 trades). The parameters sit
on a flat part of the surface (neighbouring variants score 1.043–1.050),
so the result is not a knife-edge fit to one window.
