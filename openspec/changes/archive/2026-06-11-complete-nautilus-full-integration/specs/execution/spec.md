# Delta for Execution

## MODIFIED Requirements

### Requirement: Execution Mode Configuration

The system SHALL expose an `execution_mode` config with three values: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. Default MUST be `nautilus_trade_fill`. The `--allow-native-experimental` CLI flag and the `allow_native_experimental` API field MUST be removed entirely. `compat_fixed_slippage` MUST remain available as an explicit `--execution-mode` choice for baseline comparison and rollback. `nautilus_l2_fill` MUST remain hard-rejected regardless of gate state.

(Previously: default was `compat_fixed_slippage`; `nautilus_trade_fill` required `--allow-native-experimental`; untested gates produced warning+allow behavior.)

#### Scenario: Default mode is nautilus_trade_fill

- GIVEN a backtest config with no explicit `execution_mode`
- WHEN the engine initializes
- THEN execution_mode defaults to `nautilus_trade_fill` and the backtest produces native fills via `SimulatedExchange`

#### Scenario: Compat mode explicitly selectable as fallback

- GIVEN `--execution-mode compat_fixed_slippage` is specified
- WHEN the engine initializes
- THEN the backtest runs in compat mode using `TradeSimulator`; result_class is `VALIDATED`; output includes a compatibility bridge label

#### Scenario: L2 fill mode hard-rejected regardless of gates

- GIVEN `--execution-mode nautilus_l2_fill` is selected
- WHEN the backtest initializes
- THEN the system hard-rejects with error "execution mode not supported for backtesting" regardless of gate state

#### Scenario: --allow-native-experimental flag removed

- GIVEN `--allow-native-experimental` is passed on the CLI
- WHEN the argument parser processes command-line options
- THEN the system reports an unknown argument error; the flag no longer exists

#### Scenario: allow_native_experimental API field removed

- GIVEN a run request body includes `allow_native_experimental`
- WHEN the API processes the request
- THEN the field is ignored or rejected per API versioning policy; it MUST NOT affect execution mode selection

### Requirement: Experimental Mode Guardrails

Execution modes follow a two-state gate model based on fidelity gate results for `nautilus_trade_fill`:

| Gate State | `nautilus_trade_fill` | `compat_fixed_slippage` | `nautilus_l2_fill` / unsupported |
|------------|----------------------|--------------------------|----------------------------------|
| All gates passed | Canonical (no warning, VALIDATED) | Fallback (VALIDATED) | Hard-reject |
| Any gate failed | Hard-reject (no run) | Fallback (VALIDATED) | Hard-reject |

The previous three-state model (untested/failed/passed) is replaced. Since `nautilus_trade_fill` is now default, gate checks are mandatory — there is no "warning + allow" state for the default execution mode. Failed gates block the run entirely. `compat_fixed_slippage` always produces VALIDATED results regardless of gate state.

(Previously: three-state model with untested=warning+allow+reconciliation metadata; native mode required explicit opt-in via `--allow-native-experimental`.)

#### Scenario: Default native mode with all gates passed — VALIDATED

- GIVEN `nautilus_trade_fill` is selected (default or explicit) and all four fidelity gates pass
- WHEN the backtest runs
- THEN `result_class` is `VALIDATED`; no experimental label or warning in output

#### Scenario: Default native mode with failed gates — hard-reject

- GIVEN `nautilus_trade_fill` is selected and at least one fidelity gate has failed
- WHEN the backtest initializes
- THEN the system hard-exits with a non-zero exit code listing which gate(s) failed; no backtest runs

#### Scenario: Compat mode always VALIDATED

- GIVEN `compat_fixed_slippage` is selected explicitly
- WHEN the backtest runs regardless of gate state
- THEN `result_class` is `VALIDATED`; no gate checks are enforced for compat mode

#### Scenario: No reconciliation metadata for native mode

- GIVEN a `nautilus_trade_fill` backtest that completes successfully
- WHEN metrics are written
- THEN no `reconciliation` metadata block exists; the concept of "reconciliation for untested gates" is removed since native is now the default

### Requirement: Compatibility Mode Preservation

`compat_fixed_slippage` mode MUST produce identical trade history to the current `TradeSimulator` path. No regression in existing parity tests. Results from compat mode MUST include a label indicating compatibility bridge status. Compat mode MUST NOT be silently selected when native mode fails.

(Previously: compat mode was the default with canonical status.)

#### Scenario: Compat mode matches TradeSimulator — unchanged

- GIVEN same strategy, data, and config
- WHEN a backtest runs in `compat_fixed_slippage` mode
- THEN trades, PnL, and entry/exit prices match the legacy `TradeSimulator` within declared tolerances

#### Scenario: Compat mode labeled as bridge

- GIVEN any result from `compat_fixed_slippage` mode
- WHEN results are reported or logged
- THEN output MUST include a label indicating this is a compatibility bridge, not the canonical execution model

#### Scenario: No silent fallback from native to compat

- GIVEN `nautilus_trade_fill` is the effective execution mode (default or explicit)
- WHEN a backtest encounters a gate failure or error in the native path
- THEN the system hard-exits or produces `BLOCKED` result; it MUST NOT silently switch to `compat_fixed_slippage`

## REMOVED Requirements

### Requirement: Native mode selectable without experimental flag after gates pass

(Reason: Replaced by the modified Execution Mode Configuration requirement where native is now the default; no experimental flag exists to remove.)
(Migration: Use the new two-state gate model — native default with mandatory gate checks.)

### Requirement: Native mode still gated before parity green — reject without --allow-native-experimental

(Reason: Replaced by the modified Experimental Mode Guardrails requirement; the `--allow-native-experimental` flag no longer exists. Native is default; failed gates hard-reject.)
(Migration: Gate failures now hard-reject the run entirely. No opt-in flag.)