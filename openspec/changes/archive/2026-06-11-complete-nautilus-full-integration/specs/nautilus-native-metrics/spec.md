# Delta for Nautilus Native Metrics

## MODIFIED Requirements

### Requirement: Native Result Classification No Longer Uses Experimental Metadata

When `nautilus_trade_fill` is the default execution mode and all fidelity gates pass, the metrics output MUST NOT include `native_experimental: true`, `native_warning`, `native_parity_status` with value `"experimental_not_parity_approved"`, or any other field that marks the result as experimental. Instead, the metrics MUST include `execution_mode`, `gate_status`, and `result_class` as the authoritative classification fields. When gates fail or are untested, `result_class` MUST be `"EXPERIMENTAL"` or `"BLOCKED"` per the fidelity spec — the `native_experimental` boolean MUST NOT be used as a classification mechanism.

(Previously: `_annotate_native_execution_metrics()` unconditionally set `native_experimental: True`, `native_warning: "nautilus_trade_fill is experimental..."`, and `native_parity_status: "experimental_not_parity_approved"`. These fields were always emitted for `nautilus_trade_fill` regardless of gate status.)

#### Scenario: Native mode with passed gates — no experimental metadata

- GIVEN a `nautilus_trade_fill` run where all four fidelity gates pass
- WHEN metrics are written
- THEN `metrics` does NOT contain `native_experimental`; `metrics` does NOT contain `native_warning`; `metrics` contains `execution_mode: "nautilus_trade_fill"`, `gate_status: "passed"`, `result_class: "VALIDATED"`

#### Scenario: Native mode with untested gates — EXPERIMENTAL classification via result_class only

- GIVEN a `nautilus_trade_fill` run where `fidelity_gates_summary.json` does not exist
- WHEN metrics are written
- THEN `result_class` is `"EXPERIMENTAL"`; `native_experimental` field is absent; `native_warning` field is absent; classification is conveyed via `result_class` alone

#### Scenario: Native mode with failed gates — BLOCKED classification via result_class only

- GIVEN a `nautilus_trade_fill` run where at least one gate has `gate_status: "failed"`
- WHEN metrics are written (if produced at all)
- THEN `result_class` is `"BLOCKED"`; `native_experimental` field is absent; `native_warning` field is absent

#### Scenario: Compat mode — no native-specific experimental fields

- GIVEN a `compat_fixed_slippage` run
- WHEN metrics are written
- THEN `native_experimental`, `native_warning`, `native_parity_status` are absent; only `execution_mode: "compat_fixed_slippage"`, `result_class: "VALIDATED"`, and existing compat metrics fields are present

### Requirement: Native Ledger Metrics Expose Execution Mode, Gate Status, and Cache Source Consistently

The native metrics output MUST include `execution_mode`, `gate_status`, `result_class`, and `cache_source` consistently for both execution modes. These fields are the authoritative classification for how a result may be used. The native-specific diagnostic fields (`native_fill_model`, `native_fee_model`, `native_avg_entry_fill_delta`, `native_avg_exit_fill_delta`, `native_total_trades_exported`) MUST be retained as diagnostics but MUST NOT carry classification semantics.

#### Scenario: Native diagnostics present but not classification-bearing

- GIVEN a `nautilus_trade_fill` run that completes
- WHEN metrics are written
- THEN `native_fill_model`, `native_fee_model`, `native_avg_entry_fill_delta`, `native_avg_exit_fill_delta`, `native_total_trades_exported` are present as diagnostic fields; `result_class` is determined by gate status and cache mode, NOT by the presence or absence of these diagnostic fields

#### Scenario: Execution mode present in all results

- GIVEN any backtest run (compat or native)
- WHEN metrics are written
- THEN `execution_mode` is present with value `"nautilus_trade_fill"` or `"compat_fixed_slippage"`

#### Scenario: Cache source present when cache is used

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "nautilus_native"`
- WHEN metrics are written
- THEN `cache_source` is `"nautilus_native"`; `result_class` is `"SCREENING"`

#### Scenario: Cache source null when no cache is used

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "none"`
- WHEN metrics are written
- THEN `cache_source` is `null`; `result_class` is determined by gate status

## REMOVED Requirements

(No requirements are removed. The `native_experimental` field and its associated `native_warning` and `native_parity_status = "experimental_not_parity_approved"` are removed from output, but these were implementation details, not formal spec requirements. The formal spec requirement is the MODIFIED requirement above.)