# Delta for Execution

## MODIFIED Requirements

### Requirement: Experimental Mode Guardrails

Execution modes follow a three-state gate model based on fidelity gate results:

| Gate State | `nautilus_trade_fill` | `nautilus_l2_fill` / unsupported |
|------------|----------------------|----------------------------------|
| Untested / unknown | Warning + allow + reconciliation metadata | Hard-reject |
| Tested and failed | Hard-reject | Hard-reject |
| Tested and passed | Promotion (no warning) | N/A (no gate path yet) |

Results produced under warning+allow MUST include a `reconciliation` metadata block listing which gates are untested or failing. `nautilus_l2_fill` and unsupported modes MUST always hard-reject regardless of gate state.

(Previously: Experimental modes always required a warning; no three-state model; no reconciliation metadata; hard-reject for any untested state)

#### Scenario: Native mode with untested gates — warning + allow

- GIVEN `nautilus_trade_fill` is selected and fidelity gates have not been run or are unknown
- WHEN the backtest initializes
- THEN the system logs a warning listing untested gates; results include `reconciliation` metadata with `gate_status: untested`; the backtest proceeds

#### Scenario: Native mode with failed gates — hard-reject

- GIVEN `nautilus_trade_fill` is selected and at least one fidelity gate has been tested and failed
- WHEN the backtest initializes
- THEN the system MUST reject with an error listing which gate(s) failed; no backtest runs

#### Scenario: Native mode with passed gates — promotion

- GIVEN all fidelity gates for `nautilus_trade_fill` pass (determinism x3, trade parity, event sanity)
- WHEN `--execution-mode nautilus_trade_fill` is used without `--allow-native-experimental`
- THEN the backtest runs without warning; no experimental label in output

#### Scenario: L2 fill or unsupported mode — always hard-reject

- GIVEN `nautilus_l2_fill` or an unsupported execution mode is selected
- WHEN the backtest initializes
- THEN the system MUST hard-reject regardless of gate state with an error: "execution mode not supported for backtesting"

#### Scenario: Strategy-specific minimal actor plan guardrail

- GIVEN a backtest uses the VAH-specific minimal actor plan
- WHEN results are output
- THEN metadata MUST include a warning: "experimental minimal actor plan — not for trust/edge claims"