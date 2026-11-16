# Explicit parameter checkpoint

LLM orchestration stops and waits at the parameter checkpoint. The operator supplies an explicit JSON object file and invokes:

```text
python -B scripts/run_campaign.py approve-parameters --db PATH --config-id ID --campaign-id ID --candidate-id ID --params PARAMS_JSON_PATH --expected-yaml-sha256 SHA256 --ts-ms MILLISECONDS
```

Use an isolated, intentional database and inspect the proposal first. `{}` and timestamp `0` are valid explicit inputs; neither is a default. The command validates the linked immutable library version and compares an embedded YAML `parameters` mapping when present. If no mapping exists, parameters are not derived from YAML and their provenance cannot be verified from it. Approval records the parameter hash only; it does not mint, execute, advance state, approve financially, promote paper, or arm trading.

The underlying authority permits pre-MINTED reapproval and has no actor authentication: this command is not proof of an authenticated human. Supported library APIs keep links and versions immutable; there is no atomic guarantee against unsupported raw SQL or filesystem replacement. The execution service must never call this command automatically.
