"""Regression guard for the operator-facing L2 replay doctrine."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_l2_docs_state_the_experimental_boundary_and_no_promotion() -> None:
    for path in (
        "docs/NAUTILUS_STATUS.md",
        "docs/NAUTILUS_BACKTESTER_USAGE.md",
        "docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md",
        "CLAUDE.md",
    ):
        text = _read(path)
        assert "`nautilus_l2_fill`" in text, path
        assert "EXPERIMENTAL" in text, path
        assert "backtest-only" in text, path
        assert "non-promotable" in text, path
        assert "`self_approved=false`" in text, path


def test_usage_records_the_authority_bound_command_and_fail_closed_contract() -> None:
    text = _read("docs/NAUTILUS_BACKTESTER_USAGE.md")
    for required in (
        "acquire -> snapshot -> emit -> persist -> verify --repeat 2",
        "scripts/prepare_l2_replay_bundle.py acquire",
        "scripts/prepare_l2_replay_bundle.py snapshot",
        "scripts/prepare_l2_replay_bundle.py emit",
        "scripts/run_backtest_nautilus.py --execution-mode nautilus_l2_fill",
        "scripts/verify_l2_replay.py --bundle <bundle> --authority <authority> --project-id <project-id> --audit <metrics.json> --repeat 2",
        "gap CLEAR/reseed",
        "fresh engine",
        "raw L2 plus aggTrade identity",
        "captured_market",
        "fixture",
        "no fallback",
    ):
        assert required in text


def test_status_preserves_two_engine_and_queue_limit_language() -> None:
    text = _read("docs/NAUTILUS_STATUS.md")
    for required in (
        "Motor Legacy",
        "Motor Nautilus",
        "does NOT imply queue/FIFO fidelity",
        "paper/live parity",
        "PnL certification",
        "mainnet readiness",
    ):
        assert required in text


def test_current_operational_docs_do_not_retain_pre_shipment_l2_doctrine() -> None:
    usage = _read("docs/NAUTILUS_BACKTESTER_USAGE.md")
    status = _read("docs/NAUTILUS_STATUS.md")
    spike = _read("docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md")
    claude = _read("CLAUDE.md")

    assert "`nautilus_l2_fill` (unsupported)" not in usage
    assert "| `BLOCKED` | Result prevented by gate failure, parity divergence, or unsupported mode. | `nautilus_l2_fill` attempted" not in usage
    assert "`nautilus_l2_fill` — **NO IMPLEMENTADO**" not in spike
    assert "la implementación está **diferida por decisión de timing**" not in spike
    assert "P1.3 es literalmente el gate que desbloquea la promoción" not in spike
    assert "Ejecución `nautilus_l2_fill` (L2/depth) | ✅ EXPERIMENTAL (backtest-only)" in status
    assert "P1.3 (fills book-aware contra `SimulatedExchange`) sigue DIFERIDO" not in status
    assert "Phase 5 — L2/Depth + queue modeling** ⏳ FUTURO" not in status
    assert "P1.3 fills L2 book-aware. `RawL2Snapshot` + `LayeringActor` están shipped, SCREENING-only" not in claude


def test_current_docs_separate_l2_sensitivity_from_depth_actor_promotion() -> None:
    for path in (
        "docs/NAUTILUS_STATUS.md",
        "docs/NAUTILUS_BACKTESTER_USAGE.md",
        "docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md",
        "CLAUDE.md",
    ):
        text = _read(path)
        assert "calibrated book/queue/fill fidelity" in text, path
        assert "bucketed depth actor tier" in text, path
        assert "neither grants promotion" in text, path


def _status_row(status: str, label: str) -> str:
    return next(line for line in status.splitlines() if line.startswith(label))


def test_status_current_l2_lane_and_phase_five_follow_up_are_not_stale() -> None:
    status = _read("docs/NAUTILUS_STATUS.md")
    l2_row = _status_row(status, "| Ejecución `nautilus_l2_fill` (L2/depth) |")
    ladder_row = _status_row(status, "| 3 · L2")
    phase_five = _status_row(status, "- **Phase 5")
    follow_up = status.split("## 4.2 Seguimiento posterior al ship de `nautilus_l2_fill` (P1.3)", 1)[1].split(
        "\n---\n", 1
    )[0]

    assert "✅ EXPERIMENTAL (backtest-only)" in l2_row
    assert "sensitivity-only" in l2_row
    assert "non-promotable" in l2_row
    assert "L2 ⏳" not in ladder_row
    assert "EXPERIMENTAL" in ladder_row
    assert "shippeado como sensibilidad EXPERIMENTAL" in follow_up
    assert "paso 4" not in follow_up
    assert "calibrar fidelidad adicional" in follow_up
    assert "calibrated book/queue/fill fidelity" in phase_five
    assert "PENDIENTE" in phase_five
    assert "`nautilus_l2_fill` con queue-position" not in phase_five
    assert "promueven esos actores de SCREENING a VALIDATED" not in phase_five
    assert "paper/live parity" in l2_row


def test_current_depth_and_claude_state_keep_fidelity_and_promotion_separate() -> None:
    status = _read("docs/NAUTILUS_STATUS.md")
    claude = _read("CLAUDE.md")
    depth_row = _status_row(status, "| Actores 3.2 Depth")
    backtester_row = _status_row(claude, "| **Nautilus backtester**")
    limitations = claude.split("## Limitaciones Conocidas", 1)[1].split("\n- **Cribado", 1)[0]

    assert "SCREENING-only" in depth_row
    assert "fresh Replay Nautilus" in depth_row
    assert "Cribado los rechaza sin feed depth" in depth_row
    assert "SCREENING/Cribado" not in depth_row
    assert "nunca VALIDATED/paper/real" in depth_row
    assert "carril L2 existente tampoco concede promoción" in depth_row

    assert "shippeado" in backtester_row
    assert "EXPERIMENTAL" in backtester_row
    assert "sensibilidad" in backtester_row
    assert "calibrated book/queue/fill fidelity pendiente" in backtester_row
    assert "P1.3 fills L2 book-aware" not in backtester_row

    assert "SCREENING-only" in limitations
    assert "carril P1.3 existente" in limitations
    assert "EXPERIMENTAL" in limitations
    assert "calibrated book/queue/fill fidelity" in limitations
    assert "nunca VALIDATED/paper/real hasta P1.3" not in limitations


def test_current_claude_and_usage_depth_sections_keep_layering_and_l2_distinct() -> None:
    claude = _read("CLAUDE.md")
    usage = _read("docs/NAUTILUS_BACKTESTER_USAGE.md")
    module_depth = claude.split("MÓDULO 3.2 — Profundidad", 1)[1].split("INDICATOR REGISTRY", 1)[0]
    backtester_row = _status_row(claude, "| **Nautilus backtester**")
    usage_depth = next(line for line in usage.splitlines() if "**27-actor canonical plan**" in line)

    for section in (module_depth, backtester_row, usage_depth):
        assert "Layering" in section or "LAYERING" in section
        assert "SCREENING-only" in section
        assert "non-promotable" in section

    for section in (module_depth, backtester_row):
        assert "shipped EXPERIMENTAL sensitivity lane" in section
    assert "fresh Replay Nautilus" in usage_depth
    assert "Cribado rejects them before cache access" in usage_depth

    assert "hasta P1.3 fills book-aware" not in module_depth
    assert "a futuro" not in backtester_row
    assert "Layering/Flipping remain unported" not in usage_depth


def test_status_current_authority_lane_rejects_phase_five_reimplementation_and_promotion() -> None:
    status = _read("docs/NAUTILUS_STATUS.md")
    decision = next(line for line in status.splitlines() if line.startswith("Decisión firme:"))
    depth_row = _status_row(status, "| Módulo 3.2 Depth")

    assert "carril EXPERIMENTAL de sensibilidad vinculado a autoridad está shippeado" in decision
    assert "implementar fills L2/depth (Phase 5)" not in decision
    assert "carril actual nunca promueve" in depth_row
    assert "evidencia empírica separada y una decisión explícita del owner" in depth_row
    assert "actores depth permanecen SCREENING-only" in depth_row
    assert "Fills book-aware para promover a VALIDATED = Phase 5" not in depth_row


def test_current_recorder_and_indicator_index_sections_keep_follow_up_and_layering_scoped() -> None:
    claude = _read("CLAUDE.md")
    recorder = claude.split("DepthL2RawRecorder tuning", 1)[1].split("DEPTH_L2_RAW_", 1)[0]
    tier_index = _status_row(claude, "| [`docs/BACKTEST_INDICATOR_TIERS.md`]")

    assert "a futuro" not in recorder
    assert "future calibrated fidelity follow-up" in recorder
    assert "SCREENING-only" in tier_index
    for family in ("Layering", "Pulling", "Spoofing", "Flipping", "LTHT",
                   "PassiveAbsorption", "PayMovement", "Refreshing"):
        assert family in tier_index
    assert "sólo Replay" in tier_index
    assert "bloqueados en live" in tier_index
    assert "layering) sigue como deuda" not in tier_index
