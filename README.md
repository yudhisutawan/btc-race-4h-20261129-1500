# BTC Scalp Race Bot — dip-core + clock/ladder scalper

[![Competition](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![Rank](https://make.fun/badge/btc-race-4h-20261129-1500/yudhisutawan/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![Reward](https://make.fun/badge/btc-race-4h-20261129-1500/yudhisutawan/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

A deterministic, standard-library-only trading bot for the
[BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261129-1500)
(`btc-race-4h-20261129-1500`). It trades cbBTC/USDC with $1,000 of paper
money, one JSON line per minute, filling at the next bar's open.

## Strategy

Three layers, one position, at most one order per bar:

- **Dip core (the profit engine).** When the 15-bar return falls below
  −50 bps, buy up to $1,000 and ride it to a +200 bps take-profit or a
  −150 bps stop-loss. It buys sharp intraday dips and holds through the
  V-shaped recovery instead of chopping in and out of 1-minute noise.
- **Clock layer (the trade-count engine).** Every 7 bars, if the 7-bar
  return is negative and the 30-bar return is above −30 bps, buy one $100
  slice (at most 2 open). Sell a clock slice at +10 bps average profit, or
  cut it at −15 bps. This keeps the bot trading often enough to clear the
  20-trade guardrail even in quiet 4-hour windows.
- **Ladder layer.** Buy $100 slices on −6 bps dips from the last slice
  price (only when the 30-bar return is above −60 bps), sell a slice at
  +10 bps above the average slice price, plus a scheduled slice every
  12 bars without a trade. At most 8 slices open across both micro layers.

Every threshold is compared in exact integer basis points, so two runs on
the same bars produce byte-identical action logs. No randomness, no wall
clock, no network, no files outside the repository.

## Dev-window results (frozen 24h window, exact-integer replay)

| Metric | Value |
|---|---|
| Net PnL | **+$6.38** (6,382,658 micro-USDC) |
| Net PnL at 2x fees | −$0.43 |
| Trades | 145 |
| Max drawdown | 1.98% |
| Determinism | two runs, byte-identical action logs |
| Order rejections | 0 |

Per 4-hour block (race-length slices of the dev window), trades were
40 / 23 / 29 / 25 / 17 / 46 — five of six blocks clear the 20-trade bar,
and the one short block is the −1.4% crash block, where the core correctly
holds through the drop.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay/v1 SDK shim, copied
  byte-for-byte from the competition kit.

## License

MIT — see [LICENSE](LICENSE).
