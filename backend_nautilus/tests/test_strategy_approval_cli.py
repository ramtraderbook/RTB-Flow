from scripts.run_codex_strategy_approval import (
)
from backend.signals.campaign_static_validation_adapter import validate_revised_static
def test_revised_admission_allows_only_governed_absorption_trigger_plus_delta_filter():
    assert not _validate_revised_productive_candidate(strategy, yaml.safe_dump(strategy), {\"orderflow\"})


def test_revised_campaign_static_adapter_narrowly_reconciles_absorption_r01():
    strategy = yaml.safe_load(\"\"\"name: revised
version: '1.0'
direction: LONG
primary_timeframe: 5m
required_conditions:
- {module: orderflow, indicator: absorption_active_5m, operator: '==', value: true, description: absorption}
- {module: orderflow, indicator: delta_dominance_5m, operator: '==', value: BUYERS, description: delta}
optional_conditions: {min_required: 0, conditions: []}
exit_conditions:
- {module: orderflow, indicator: liq_cascade_active, operator: '==', value: true, description: exit}
stop_loss: {type: fixed_pct, value: 0.5}
take_profit: {type: rr_ratio, value: 1.5}
position_size: {sizing_mode: convergence, base_pct: 2.0, per_extra_optional: 0.5, max_pct: 3.0}
\"\"\")
    assert validate_revised_static(strategy).is_valid
    strategy[\"required_conditions\"][1][\"indicator\"] = \"cvd_4h\"
    assert not validate_revised_static(strategy).is_valid
    _materialize_campaign_acceptance_examples,
    _smoke_argv,
    _validate_revised_productive_candidate,
)
import yaml
def test_smoke_uses_approved_reference_capital():
    assert argv[argv.index(\"--capital\") + 1] == \"5000.0\"


def test_revised_admission_allows_only_governed_absorption_trigger_plus_delta_filter():
    strategy = yaml.safe_load(\"\"\"name: revised\
    assert _validate_revised_productive_candidate(strategy, yaml.safe_dump(strategy), {\"orderflow\"})
    strategy[\"required_conditions\"][1][\"indicator\"] = \"cvd_4h\"
    assert not _validate_revised_productive_candidate(strategy, yaml.safe_dump(strategy), {\"orderflow\"})
def test_cli_start_requires_authored_bundle_not_validated_candidate():
    assert not hasattr(args, \"yaml_path\")


def test_cli_revised_admit_requires_bound_bundle_and_allowed_root():
    args = parser().parse_args([
        \"--db\", \"flow.db\", \"--results-root\", \"results\", \"revised-admit\",
        \"--operation-id\", \"op\", \"--bundle-path\", \"bundle.json\", \"--allowed-root\", \"inputs\",
    ])
    assert (args.command, args.operation_id, args.bundle_path, args.allowed_root) == (
        \"revised-admit\", \"op\", \"bundle.json\", \"inputs\"
    )
from scripts.run_codex_strategy_approval import (
    _materialize_campaign_acceptance_examples,
    _smoke_argv,
    parser,
)
def test_campaign_acceptance_adapter_expands_authored_date_windows(tmp_path):
    assert payload[\"examples\"][0][\"side\"] == \"short\"


def test_smoke_uses_approved_reference_capital():
    argv = _smoke_argv(
        strategy_name=\"alpha\",
        strategies_dir=\"strategies\",
        date_from=\"2026-01-01\",
        output=\"results/smoke\",
        reference_capital=5000.0,
    )

    assert argv[argv.index(\"--capital\") + 1] == \"5000.0\"
    assert payload[\"examples\"][0][\"window\"] == {
        \"from\": \"2026-01-01T00:00:00Z\",
        \"to\": \"2026-01-02T00:00:00Z\",
    }
    assert payload[\"examples\"][0][\"side\"] == \"short\"
@@
import json

from scripts.run_codex_strategy_approval import (
    _materialize_campaign_acceptance_examples,
    parser,
)
@@
def test_cli_start_requires_authored_bundle_not_validated_candidate():
@@
    assert not hasattr(args, \"yaml_path\")


def test_campaign_acceptance_adapter_expands_authored_date_windows(tmp_path):
    source = tmp_path / \"acceptance_examples.json\"
    source.write_text(
        json.dumps(
            {
                \"schema_version\": 1,
                \"meta\": {
                    \"strategy_yaml_sha256\": \"a\" * 64,
                    \"generated_at\": \"codex-bundle\",
                },
                \"examples\": [
                    {
                        \"example_id\": \"signal\",
                        \"description\": \"signal\",
                        \"window\": {\"from\": \"2026-01-01\", \"to\": \"2026-01-02\"},
                        \"expectation\": \"signal_emitted\",
                        \"side\": \"SHORT\",
                        \"count_min\": 1,
                    }
                ],
            },
            sort_keys=True,
            separators=(\",\", \":\"),
        )
    )

    adapted = _materialize_campaign_acceptance_examples(source)

    assert adapted.name == \"acceptance_examples.campaign.json\"
    payload = json.loads(adapted.read_text())
    assert payload[\"examples\"][0][\"window\"] == {
        \"from\": \"2026-01-01T00:00:00Z\",
        \"to\": \"2026-01-02T00:00:00Z\",
    }
