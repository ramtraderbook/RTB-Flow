# Nautilus CI Fidelity Fixture Data

Tiny real-market fixture used by Nautilus fidelity gates when `PROJECT_ROOT/data` is not available, such as GitHub Actions.

## Origin

- Symbol: `btcusdt`
- aggTrades/OI day: `2026-03-10`
- 1m kline seed day: `2026-03-09`
- Source: local Binance historical parquet under `data/btcusdt/`

## Contents

| Path | Rows | Columns |
|---|---:|---|
| `btcusdt/aggTrades/2026-03-10.parquet` | 50.000 | `agg_trade_id`, `price`, `quantity`, `first_trade_id`, `last_trade_id`, `timestamp`, `is_buyer_maker` |
| `btcusdt/oi_history/2026-03-10.parquet` | 288 | `timestamp`, `sum_open_interest`, `sum_open_interest_value` |
| `btcusdt/klines_1m/2026-03-09.parquet` | 1.440 | `open_time`, `open`, `high`, `low`, `close`, `volume`, `close_time`, `quote_volume`, `trades`, `taker_buy_volume`, `taker_buy_quote_volume` |

The total parquet payload must stay below `1 MB`.

## Regeneration

```bash
python scripts/regenerate_ci_fixtures.py \
  --source data \
  --output backend_nautilus/tests/fixtures/data \
  --symbol btcusdt \
  --day 2026-03-10 \
  --klines-day 2026-03-09 \
  --agg-rows 50000 \
  --compression zstd
```
