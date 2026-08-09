# BB Squeeze Ignition v1

Отдельная signal-only стратегия для Bybit и BingX. Торговых команд и приватных API в ней нет. Решение принимает только машина `4H squeeze → projected 4H expansion → closed 5M ignition → first closed 15M confirmation`.

## Безопасный режим

В `config/bb_squeeze_ignition_v1.yaml` зафиксированы:

```yaml
signal_only: true
auto_trading_enabled: false
live_enabled: false
automatic_optimization: false
```

При `live_enabled: false` сигналы сохраняются с `telegram_status=NOT_REQUESTED` и не создают записи в outbox. Команды проверки Telegram намеренно нет до ручного одобрения replay.

## Данные

```bash
export IMPULSE_DATA_ROOT=/srv/bb-squeeze-ignition-data
```

В каталоге создаются общий cache-first `market_cache.db`, отдельные replay state DB и отчёты. Уже сохранённые диапазоны повторно не загружаются.

## Команды

```bash
python ignition_runner.py health
python ignition_runner.py replay --days 90
python ignition_runner.py replay --days 90 --no-api
python ignition_runner.py replay --days 90 --exchange bybit --symbol BTCUSDT
python ignition_runner.py scan-once --frame 4h --frame 15m --frame 5m
python ignition_runner.py orchestrator
```

`orchestrator` — единственный writer. На общей границе он ждёт старший delay и выполняет строго `4H → 15M → 5M`. 5M и 15M обрабатывают только инструменты с активным эпизодом. Cursors хранят время последней свечи и обеспечивают последовательный catch-up после рестарта.

## Replay artifacts

Каждый запуск создаёт отдельный каталог с `replay_report.json`, `squeeze_episodes.csv`, `ignition_signals.csv`, `signal_outcomes.csv`, `hypothesis_report.csv`, `missed_user_pumps.csv`, `false_breakouts.csv` и PNG-подборками. `positive_pumps.csv` подключается через `--positive-pumps`.

Параметры replay не оптимизируются, вариант автоматически не выбирается, а статистический отчёт не объявляет гипотезу доказанной.
