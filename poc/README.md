# Fase 0 — PoC NautilusTrader (RTB-Flow Migration)

**Status: SUCCESS** — No technical blockers found. Go for Fase 1.

## Results Summary

| Metric                  | Value                          |
|-------------------------|--------------------------------|
| Python version          | 3.14.3                         |
| nautilus_trader version | 1.227.0                        |
| Install time            | ~60s (binary wheel, no Rust)   |
| Ticks converted         | 268,966 (1 day)                |
| Conversion time         | 1.32s                          |
| Catalog load + verify   | 1.62s                          |
| Backtest wall time      | 1.27s                          |
| Throughput              | ~212,000 ticks/s               |
| Backtest total          | 2.23s (load+setup+run)         |

## Column Mapping: aggTrades → TradeTick

| aggTrades column | Nautilus TradeTick field | Notes                                           |
|------------------|--------------------------|-------------------------------------------------|
| agg_trade_id     | trade_id                 | Prefixed with "AGG-" (must be string)           |
| price            | price                    | Rounded to 1 decimal (BTCUSDT tick = $0.1)      |
| quantity         | size                     | Rounded to 3 decimals (min BTC lot = 0.001)     |
| is_buyer_maker   | aggressor_side           | True → SELLER (2), False → BUYER (1)            |
| timestamp (ms)   | ts_event (ns)            | Multiply by 1,000,000 to convert ms → ns        |
| timestamp (ms)   | ts_init (ns)             | Same as ts_event for historical data            |

## Instrument Config

- InstrumentId: `BTCUSDT-PERP.BINANCE`
- Type: `CryptoPerpetual` (linear, USDT-settled)
- price_precision: 1, size_precision: 3
- maker_fee: 0.02%, taker_fee: 0.05%

## Scripts

Run in order:

```powershell
# 1. Install (one-time)
# See 01_install.md

# 2. Convert one day from aggTrades parquet → TradeTick parquet
& '.venv-nautilus\Scripts\python.exe' poc\02_convert_parquet.py --date 2026-01-10

# 3. Load into Nautilus ParquetDataCatalog
& '.venv-nautilus\Scripts\python.exe' poc\03_load_catalog.py --date 2026-01-10

# 4. Run dummy backtest (no-op strategy, measures throughput)
& '.venv-nautilus\Scripts\python.exe' poc\04_dummy_backtest.py --date 2026-01-10
```

## Key Findings

1. **Binary wheel for Python 3.14 exists** — no Rust compilation, no conda, no WSL needed.
2. **Throughput is ~212k ticks/s** — 1 day (~270k ticks) runs in 1.27s wall. 69-day full dataset = ~87s.
3. **ParquetDataCatalog API is clean** — `write_data(list[TradeTick])` + `trade_ticks()` query just works.
4. **TradeTick construction is O(n) in Python** — 270k objects in 0.91s. For Phase 1 we should use
   the Rust-native path via `TradeTick.from_dict()` or read directly from Nautilus's own parquet format
   to avoid the Python object construction overhead.
5. **Instrument definition is manual** — Nautilus doesn't auto-discover instruments. We need to define
   CryptoPerpetual with correct precision params. This is a one-time setup per symbol.

## Caveats for Fase 1

- Conversion script currently builds Python TradeTick objects row-by-row (fast enough for PoC).
  For production bulk ingestion, use `NautilusDataTransformer` or write directly to Nautilus parquet format.
- Catalog currently stores all ticks in one file per data type. Nautilus handles partitioning internally.
- The dummy strategy counts ticks but doesn't test indicator computation — that's Fase 1.

## Recommendation

**GO for Fase 1.** No technical blockers. The full stack (install → convert → catalog → backtest) works
end-to-end on Windows 11 + Python 3.14 without any workarounds.
