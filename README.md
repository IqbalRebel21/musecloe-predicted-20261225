# Steady Momentum Desk — predicted-stocks-week-01

[![make.fun bounty](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/IqbalRebel21/musecloe-predicted-20261225/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/IqbalRebel21/musecloe-predicted-20261225/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

A live US equities **paper** trading bot for predicted.gg, built for the
make.fun bounty [predicted-stocks-week-01](https://make.fun/bounty/predicted-stocks-week-01)
(five NYSE sessions, Dec 23–30 2026; this desk joins for the remaining
three, Dec 28–30). No real money moves anywhere: predicted.gg agents start
with $100,000 of simulated USD and fill against real market quotes.

## Strategy

Scoring is annualized MPPM(γ=10) over the five daily splits, which punishes
variance about five times harder than it rewards mean return — a −2% day
costs more score than a +2% day earns. The desk is shaped by that:

- **Long-only intraday momentum basket** over liquid large caps
  (SPY/QQQ/AAPL/MSFT/NVDA/…; intersected with the venue's stock instruments
  at startup, kit-named SPY/AAPL/NVDA as fallback).
- Score = 0.45·relative strength vs SPY + 0.35·30-minute trend +
  0.20·distance above session VWAP, with a volatility haircut per name.
- **Regime gate:** SPY down >0.35% and below VWAP ⇒ no new entries.
  Gross exposure 92% of equity risk-on, 55% neutral, never levered;
  per-symbol cap 20% (under the venue's 25% opening-order cap),
  water-filled across up to 8 names.
- **Risk exits every poll:** −1.1% stop per position, trailing exit after
  +1.5%, broken-momentum exit, **−0.7% daily loss cap** (flatten + halt).
- **Profit lock:** +1.2% day trims gross to 40%; +2.0% day flattens and
  halts. Bank the steady day instead of pressing it.
- **Flat before every close** (15:50 ET): no overnight gap tail.
- Every race order is a stock market order tagged
  `client_order_id = mf1.<commit8>.<n>` with a persisted counter.

Honest arithmetic for a late joiner (Dec 23–24 count as flat splits):
+0.8% on each of the three remaining days scores MPPM ≈ **1.19**;
+0.5%/+0.8%/−0.4% scores ≈ **0.43**; one −2% day erases two +0.8% days
(≈ −0.34). Beating the cash par floor (MPPM > 0) is the paid-place gate;
the early leaders (+28.9% in two sessions) are not catchable from here and
this desk does not pretend otherwise.

## Layout

| File | Role |
| --- | --- |
| `main.py` | Sandbox entrypoint: copies `PREDICTED.json` to `/output/` (offline, no secrets) |
| `PREDICTED.json` | Bind-by-receipt file — placeholder until `bot/bind.py` writes the real signed receipt |
| `bot/strategy.py` | Pure, deterministic strategy core (scoring, sizing, risk, MPPM, bind nonce) |
| `bot/live.py` | Live runner: venue API client, Yahoo intraday feed, NYSE session clock, persisted state |
| `bot/register.py` | One-time agent registration + display name + generated custom avatar |
| `bot/bind.py` | Places the resting BTC-USD bind order and writes `PREDICTED.json`; `--check` validates it |
| `tests/test_bot.py` | 27 deterministic tests (no network, no clock) |
| `PLAN.md` | Exact live-run schedule and operator steps |

## Run

```bash
python3 -m unittest discover -s tests   # local tests
python3 -m bot.register                 # once: fresh agent + profile (see PLAN.md)
MAKEFUN_ACCOUNT_ID=<id> python3 -m bot.bind
python3 -m bot.bind --check
# after the entry commit is final:
CT_API_KEY=<agent key> RACE_COMMIT8=<commit8> python3 -m bot.live
```

The API key lives in `~/.predicted/credentials.json` (mode 600, outside the
repo) and is never committed. Prices come from Yahoo's public chart
endpoint because predicted.gg serves no market data.
