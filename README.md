# Impulse Simple v1

Signal-only scanner for active Bybit linear USDT perpetual contracts. It does not use private APIs, open trades, calculate position size, or place orders.

The live decision is exactly:

```text
recent 4H Bollinger squeeze
→ five 1H binary features A–E
→ 3/5 = PREPARE
→ breakout above previous Local High 20 and 4/5 = EARLY
→ exactly the next closed 1H candle holds level, SMA5>SMA10>SMA30, MACD rises = CONFIRMED
```

Volume, Open Interest, funding, BTC and liquidity are display-only context. They never block PREPARE or EARLY.

## Isolation

This worktree is the `impulse-simple-v1` branch. Its entry point is `runner.py`; `main.py` delegates to it. The legacy scanner modules are retained only as inherited source files and are not called by the new runner.

## Installation

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and (when used) `TELEGRAM_THREAD_ID` stay in the environment/.env file and are not logged. Without them, scan state and signals still persist but no messages are delivered.

## Operations

Enable only the hourly orchestrator timer. It runs 4H first and then 1H on 4H boundaries; the separate 4H unit is manual-only. `flock` plus the orchestrator prevents parallel SQLite writers:

```bash
systemctl enable --now impulse-simple-1h.timer
python orchestrator.py                 # close + 60 seconds; 4H first at a 4H boundary
python runner.py scan --timeframe 4h   # manual diagnostic only
python runner.py test-telegram         # getMe, then a message in the configured thread
python health.py                        # technical health checks
python health.py --daily-report --send  # one administrative report per UTC day
```

The local `data/impulse_simple.db` is both the candle cache and crash-safe state store. At startup a new instance processes the latest closed 1H candle; later restarts replay every missed closed candle after the stored cursor, with database-backed de-duplication.

## Replay

Do not attach Telegram before the replay has been reviewed. Run it into a fresh database path:

```bash
python runner.py replay --days 90 --database data/replay_90d.db --report-dir reports/replay_90d
```

The command uses the live state machine and same configuration, never looks ahead when forming signals, and creates:

- `replay_report.json` — signal frequency, gaps, symbols and state totals;
- `early_outcomes.csv` — Return/MFE/MAE from 1H through 72H for each EARLY.

It prints only that the technical replay completed; frequency and outcomes require manual user review. Do not change thresholds automatically if the target range is missed.

## Verification

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall -q config market indicators strategies storage notifications backtest runner.py health.py
```

The unit suite covers the specified indicator formulas, A–E conditions, Local High’s exclusion of the current candle, PREPARE → EARLY → CONFIRMED, same-bar PREPARE/EARLY suppression, and expiration.
