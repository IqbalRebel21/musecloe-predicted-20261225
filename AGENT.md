# AGENT.md — Steady Momentum Desk (predicted-stocks-week-01)

- Paper only: predicted.gg simulated USD, no real money, no fees.
- Sandbox entrypoint `main.py` only copies `PREDICTED.json` to `/output/`;
  live trading is `bot/live.py` on the entrant's machine.
- Never commit `CT_API_KEY`, `~/.predicted/credentials.json`, desk state,
  or a claim code. Credentials live outside the repo, mode 600.
- Race orders: stock only, `time_in_force=day`, tagged
  `mf1.<commit8>.<n>` with the persisted counter. The one bind order is a
  resting BTC-USD limit at $1 that never fills.
- Do not change code or resubmit a new commit after the first race order:
  tags must match the submitted commit8.
- Keep the custom display name and avatar set through the deadline
  (intake gate). Flat before every close; daily loss cap and profit lock
  in `bot/strategy.py` are deliberate MPPM(γ=10) choices, not bugs.
- Operator sequence and session schedule: see PLAN.md.
