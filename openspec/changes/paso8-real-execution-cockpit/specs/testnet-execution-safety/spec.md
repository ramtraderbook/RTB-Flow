# Delta for Testnet Execution Safety

## MODIFIED Requirements

### Requirement: Real-Capital Block — Hard TESTNET Assertion Before Node Build

When `--testnet-exec` is used, `run_live_nautilus.py` MUST assert `environment == TESTNET`
before building the `TradingNode`. Any config or key set that targets mainnet MUST
cause a hard exit (non-zero return code) with an error message. API keys MUST NEVER
appear in any log line, exception message, or stdout output. `TESTNET_*` environment
variables (`TESTNET_EXEC_ENABLED`, `TESTNET_EXEC_DRY_RUN`,
`BINANCE_FUTURES_TESTNET_API_KEY`, `BINANCE_FUTURES_TESTNET_API_SECRET`, and any
`TESTNET_MAX_*` caps) MUST NEVER be readable by, or used as a fallback for, the
mainnet execution path (`--real`/`--mainnet-exec`, `assert_mainnet_safe`, or the
mainnet `ExecutionGate`/`LiveRiskEngineConfig`). This mirrors the equivalent
constraint on the mainnet side (see `mainnet-execution-safety`): the two variable
namespaces are strictly partitioned with no cross-reads in either direction.
(Previously: this requirement only asserted the testnet-vs-mainnet environment
check; it did not yet need to state a cross-namespace isolation invariant because
no mainnet execution path existed.)

#### Scenario: Mainnet environment detected — hard exit, no node built

- GIVEN `--testnet-exec` is set but config resolves to a mainnet endpoint
- WHEN the startup assertion runs
- THEN the process exits with a non-zero return code before `TradingNode` is instantiated
- AND the error message identifies the environment mismatch without revealing key values

#### Scenario: API keys absent from all log output

- GIVEN any run (with or without `--testnet-exec`)
- WHEN any log line, exception traceback, or stdout output is captured
- THEN no string matching `BINANCE_FUTURES_TESTNET_API_KEY` or `BINANCE_FUTURES_TESTNET_API_SECRET` values appears

#### Scenario: Mainnet path never reads TESTNET_* vars

- GIVEN `TESTNET_EXEC_ENABLED=true` and valid `BINANCE_FUTURES_TESTNET_API_KEY`/
  `_SECRET` are set, and no `MAINNET_*` vars are set
- WHEN the mainnet execution path (`--real`/`--mainnet-exec`) resolves its own
  config (enabled flag, dry_run flag, API keys)
- THEN none of the `TESTNET_*` values are consulted or substituted; the mainnet
  path resolves to its own defaults (`enabled=false`, `dry_run=true`, no keys) and
  `assert_mainnet_safe` hard-exits per its own gate chain

#### Scenario: Testnet path never reads MAINNET_* vars

- GIVEN `MAINNET_EXEC_ENABLED=true` and mainnet API keys are set, and no
  `TESTNET_*` vars are set
- WHEN the `--testnet-exec` path resolves its own config
- THEN none of the `MAINNET_*` values are consulted or substituted; the testnet
  path resolves to its own defaults and behaves exactly as if no mainnet vars
  existed
