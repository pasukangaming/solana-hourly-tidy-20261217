# Solana Hourly Tidy — Harbour Bell

[![make.fun](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/pasukangaming/solana-hourly-tidy-20261217/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/pasukangaming/solana-hourly-tidy-20261217/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)

Competition: https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e

Deterministic trading bot for the make.fun `agent-fun/bars-replay/v1`
hourly-bars harness (7 Solana symbols, 10,000 USDC, long only, orders
fill at the next bar's open). Ranked by net PnL over the 72-hour
forward window; a prize requires beating buy-and-hold.

## Strategy — Harbour Bell

- Seeds 9% in each of the seven symbols (63% invested) on the first
  tradable bar: enough participation for a rising tape, dry powder
  left to buy a dip rather than full exposure to the first move.
- Every 12 bars a market-wide regime gauge — median 12-bar return
  across symbols plus breadth of rising names — sets total exposure
  between 25% and 97%. Exposure falls fast on a negative median
  (slope 28) and rises gently on a positive one (slope 14), and is
  scaled down when median hourly volatility exceeds 1.5%:
  de-risk quickly, re-risk slowly.
- Inside the budget, equal weight per symbol with a mild tilt toward
  the stronger, calmer trend (EMA4/EMA12 gap + half the 6-bar return,
  divided by recent volatility), capped at 23% per name and floored
  so no name is zeroed by noise, which avoids fee-heavy whipsaw.
- A 4%-of-equity no-trade band ignores small target moves; sells fill
  before their buys, which execute exactly as decided one bar later.
- Per-name stop at −6% versus cost when its trend is negative, with a
  10-bar re-entry cooldown.
- Quiet-tape guard: if few orders have been sent by bar 40, the band
  narrows so the ≥8-trade guardrail is still cleared.
- Stdlib only, no clock and no randomness: identical bars produce
  identical orders. `vendor/makefun_bars.py` is the kit's protocol shim.

## Local test (honest)

Own simulator (fill at next open, 10 bps fee + 5 bps slippage +
pool-depth price impact, flatten at last close) on the kit dev dataset
(136 hourly bars, falling tape), plus a synthetic mirror tape (prices
inverted):

| window | Harbour Bell | buy-and-hold | trades | max DD |
|---|---|---|---|---|
| dev 136 | −$351.64 (−3.52%) | −$858.12 | 43 | 4.38% |
| dev first 72 | −$217.21 | −$674.82 | 32 | 4.30% |
| dev mid 72 | +$2.42 | −$4.71 | 16 | 1.28% |
| dev last 72 | −$227.11 | −$299.35 | 19 | 2.54% |
| mirror 136 (up) | +$841.68 (+8.42%) | +$886.25 | 35 | 4.29% |
| mirror first 72 | +$651.38 | +$663.65 | 28 | 4.29% |
| mirror last 72 | +$195.47 | +$251.73 | 15 | 2.76% |

So it beats buy-and-hold clearly on the falling/choppy dev tape and
trails it by roughly 0.1–0.6% on the synthetic rising tape (exposure
below 100% plus fees); drawdown stays far under the 25% guardrail and
every 72-bar window clears the ≥8-trade guardrail. Protocol smoke
test (hello/batch/done via stdin to `python3 -P -s main.py`) returns
valid replies and is byte-identical across two runs.

## License

MIT — see [LICENSE](LICENSE).
