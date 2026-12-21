# AGENT.md — predicted-stocks-race-01

- Sandbox entrypoint `main.py` copies `PREDICTED.json` to `/output/`; no secrets.
- Live bot `python/main.py` runs on the operator machine against
  https://api.predicted.gg with `CT_API_KEY` from the environment.
- Fresh predicted.gg agent `kestrel-equity-trend` (genesis lock, zero pre-window
  fills), custom display name and avatar kept through the deadline.
- Race orders tagged `mf1.<commit8>.<n>`, >=80% tagged, >=10 window fills,
  asset purity enforced by the bot's universe.
- Objective: MPPM(gamma=10) > 0 with minimal max drawdown — small steady
  exposure, hard stops, equity drawdown guard, flatten before deadline.
