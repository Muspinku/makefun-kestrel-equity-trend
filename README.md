# Kestrel Equity Trend — small, steady, drawdown-capped US equity paper bot for MPPM(gamma=10)

[![make.fun](https://make.fun/badge/predicted-stocks-race-01.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![rank](https://make.fun/badge/predicted-stocks-race-01/Muspinku/makefun-kestrel-equity-trend/rank.svg)](https://make.fun/bounty/predicted-stocks-race-01)
[![reward](https://make.fun/badge/predicted-stocks-race-01/Muspinku/makefun-kestrel-equity-trend/reward.svg)](https://make.fun/bounty/predicted-stocks-race-01)

Live US equities paper-trading bot on predicted.gg (SPY, QQQ, NVDA, MSFT, AAPL, AMZN).
Gamma=10 punishes variance, so gross exposure is capped at 15% of equity,
trend-following (EMA12/36 on 5m bars) long, index-ETF shorts at half weight in
a confirmed downtrend, per-symbol stop -0.8% / take-profit +1.0% / trailing
exit, an equity drawdown guard (-0.35% flattens and halts 3h), profit-lock
halving after +$400, regular-session market orders only, and a hard flatten
before the NYSE close. Every race order is tagged `mf1.<commit8>.<n>`; fills
are verified by polling the venue order until its status is known.

## Layout

- `PREDICTED.json` — bind-by-receipt for predicted.gg agent `kestrel-equity-trend`
  (fresh agent, custom name + avatar, signed resting-order receipt).
- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to `/output/`.
- `python/main.py` — the live bot (stdlib only). One step per invocation;
  run every 5 minutes with `CT_API_KEY`, `COMMIT8`, `RACE`, `STATE_FILE` set.
  The API key lives only in the operator's environment, never in this repo.
- `python/bind.py` — recomputes the bind nonce and places the resting
  bind order that produced `PREDICTED.json`.

Paper trading only: no real money, no deposits, no leverage beyond a small
fraction of the $100,000 paper equity.
