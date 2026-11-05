# Offline funding-price proxy audit

```text
.venv-nautilus/Scripts/python.exe -B scripts/audit_funding_proxy.py --funding-json <raw.json> --klines-dir <directory> --from 2026-01-01 --to 2026-01-31
```

Input is an array of raw Binance BTCUSDT fundingRate records with fundingTime (Unix milliseconds), fundingRate and markPrice. The compact funding-rate table is not suitable: it lacks marks and raw timestamps. The directory contains daily UTC `YYYY-MM-DD.parquet` 1m files with integer millisecond open_time and close_time and numeric close. Only days needed by observed settlements are opened, including the preceding day at midnight. A missing file or minute is reported, never filled. Files are read-only.

The optional `--from` and `--to` are paired, inclusive UTC dates. Only records whose snapped boundary falls within those dates are compared. Coverage enumerates every 8h boundary in that interval and lists missing funding windows. Without dates, coverage is explicitly `observed` and spans only the minimum through maximum observed boundary; it makes no claim about any larger requested period. Empty input has `no-data` status. Otherwise `complete` means no missing funding, marks or minutes within the stated scope; `partial` means at least one such gap. Mark and minute gap counts concern observed funding records, not missing funding windows. Missing marks and minutes yield null comparisons.

The downloader's 8h grid and 5-second tolerance apply; raw timestamps and signed offsets remain in output. Identical funding records merge, conflicting records and distinct timestamps on one boundary fail. Kline minute boundaries, duplicate minutes, finite rates and positive finite prices are validated. Success, including incomplete data, emits JSON on stdout and exits 0. Invalid input emits `error:` on stderr and exits 2 without modifying inputs.

The proxy is the last minute close at boundary minus 1 ms, approximating the 5m boundary close. Per BTC, error is proxy cash flow minus mark cash flow: LONG `-(proxy - mark) * rate`, SHORT the opposite. Output includes source paths, coverage, individual differences and signed/absolute summary statistics; preserve the original inputs for reproducibility.

This is a price-proxy sensitivity diagnostic, **not strategy PnL, position-aware settlement accounting, or a backtest/live fidelity certification**. It does not reproduce holder, partial-fill, bar-gap or settlement eligibility logic. Actual archived-data measurement is a separate operation.

## Observed measurement (2026-11-05)

The run for **2026-07-25 through 2026-09-01** matched **117/117** expected settlements (39 days), with no missing funding records, marks or boundary minutes. Public Binance settlement marks were compared with existing archived UTC klines; input hashes before/after were identical. The CLI exited 0 with empty stderr.

| Metric | Observed value |
|---|---:|
| Mean absolute funding error per BTC per settlement | 0.000144553803605909 USDT |
| Maximum absolute funding error per BTC per settlement | 0.0020594862320009273 USDT |
| Median absolute funding error per BTC per settlement | 0.00001744136318579418 USDT |
| Mean absolute price discrepancy | 1.8700450205984904 USDT |
| Maximum absolute price discrepancy | 20.59486232000927 USDT |

Errors above are normalized to one BTC; opposite positions reverse the sign. These small observed differences do not establish a universal bound or validate actual position eligibility, quantities, native replay bar construction, partial fills or PnL. The funding model was **not changed**.

Local, gitignored evidence is under `tmp/funding-proxy-20261105/`: `manifest.json` records the public source URL, retrieval time and input hashes; `funding_raw.json` preserves the response; `stdout.json`, `stderr.txt`, `checks.json` and `summary.json` retain the result. Raw response SHA-256: `03b1eee26021f59d78ee8218aeacdf086a20818c8a4bf1f8651501c1aa30caaf`. Diagnostic SHA-256 at measurement: `40eb96aaf051cf364579b3a635b2312c1e11f1f96d3a52516e29eea4da1ea741`. Raw data is not embedded in this document.
