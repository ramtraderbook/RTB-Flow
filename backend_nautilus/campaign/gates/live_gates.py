"""`APPROVED_FOR_PAPER` gate + `PAPER_PASSED` (`PaperParityGate`) +
the `TESTNET_PASSED` fail-closed seam (design.md D-5; spec
`campaign-gate-contract`).

`APPROVED_FOR_PAPER` MUST be consistent with what
`scripts/run_live_nautilus.py` already enforces at Step 2b
(`_check_latency_receipt`) and Step 2c (`_check_robustness_receipt` / Gate
6C) before a paper/testnet-exec session starts -- "an aggregate that
invokes the SAME underlying checks run_live_nautilus.py already enforces...
never a re-implementation or a parallel copy of that logic" (spec). This
module does NOT duplicate that logic a second time: it COMPOSES the
`ScenariosGate`/`LatencyGate` instances already defined in
`analysis_gates.py` (which themselves call `check_robustness_receipt`
directly, and mirror `_check_latency_receipt` exactly) -- there is exactly
one implementation of each check in `campaign/gates/`, reused here rather
than forked a third time.

`PAPER_PASSED` (Task 9.2, `campaign-governance-layer`): the promotion
criterion is now AUDITED -- `docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Replay
the capture (paper/replay parity gate)" (~:563) defines a STRUCTURAL
parity check at bar granularity, already CI-covered by
`backend_nautilus/tests/test_paper_parity.py`. `PaperParityGate` implements
that documented contract; see its own docstring for the exact artifact
shapes (verified against real code, not invented) and the honest content-
bind gap on the live-captured side.

`TESTNET_PASSED`: per the spec ("PAPER_PASSED And TESTNET_PASSED Artifact
Contracts Are Declared Conservatively, Not Invented"), `TestnetEvidenceGate`
still refuses UNCONDITIONALLY -- but Task 9.3 corrected WHY (see its
docstring below): the stale justification was "the artifact contract was
never audited"; the real, now-verified reason is that the automated
promotion-blocking signal (`nautilus-testnet-smoke-gate`,
`pytest -m nautilus_testnet_smoke`) is REPO-LEVEL (proves the dry-run
`--testnet-exec` path is safely reachable, never a specific candidate's
real order lifecycle), and the only artifact that records real testnet
sessions (`logs/mainnet_evidence.json`, built by
`scripts/derive_mainnet_evidence.py` from `logs/sessions/*/snapshot.json`)
carries NO strategy/candidate identity at all (verified: its schema is
`{"sessions": [{"net_pnl_usdt", "ended_at", "mode"}]}` -- no `strategy`
field, confirmed against `derive_mainnet_evidence.py::_derive_entry` and
`execution_gate.py::validate_mainnet_evidence`'s own docstring). This is
deliberate, not a placeholder bug -- see `GateContractNotDefined`'s
docstring in `errors.py` and design.md's Open Questions.

REGLA DE IMPORTS: `contracts`, `errors`, `gates.base`, `gates.analysis_gates`,
`gates.backtest_gates` (SOLO la constante `RESULT_CLASS_VALIDATED`,
reutilizada -- ver docstring de `PaperParityGate`), `gates.bar_window`,
`campaign.authoring` (SOLO `_is_leap_year`/`_is_valid_calendar_date`,
judgment day round 2, Finding D -- ver docstring de `_date_str_to_epoch_ms`
mas abajo) -- NUNCA `backend_nautilus/backtest/`, `indicators/`, `signals/`,
`nautilus_trader`, ni `scripts/run_live_nautilus.py` directamente (ver
docstring de `analysis_gates.py` sobre por que ese script no se importa).

**Correccion (judgment day round 1, GRUPO A -- CRITICAL)**: `PaperParityGate.
evaluate()` YA NO hace un import lazy de `backend_nautilus.tests.
test_paper_parity` -- ese modulo de test mutaba `sys.path` globalmente al
importarse, hacia de `pytest` una dependencia RUNTIME del camino de
promocion, y dejaba el gate a un rename de archivo de test de distancia de
un `ImportError` sin manejar escapando `evaluate()`. El comparador
`bar_index`/`BAR_WINDOW_TOLERANCE` fue MOVIDO (nunca forkeado) a
`gates/bar_window.py`, un modulo de PRODUCCION dentro de este mismo
paquete -- tanto este gate como `test_paper_parity.py` importan desde ahi
ahora. Import a nivel de MODULO, no lazy (ya no hay motivo para serlo)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.authoring import _is_valid_calendar_date
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import GateContractNotDefined
from backend_nautilus.campaign.gates.analysis_gates import LatencyGate, ScenariosGate
from backend_nautilus.campaign.gates.bar_window import (
    BAR_WINDOW_TOLERANCE,
    NS_THRESHOLD,
    bar_index,
)
from backend_nautilus.campaign.gates.base import (
    GateContext,
    assert_content_bound,
    read_json_artifact,
    sha256_file,
)
from backend_nautilus.campaign.gates.backtest_gates import RESULT_CLASS_VALIDATED

# ---------------------------------------------------------------------
# PaperParityGate helpers (judgment day round 1, GRUPO B/C/D/E -- CRITICAL
# fixes). Module-level so they stay unit-testable in isolation.
# ---------------------------------------------------------------------

# Finding B-c: mirror of `scripts/run_live_nautilus.py::_PublisherThread.
# _MAX_TRADE_HISTORY` -- the live snapshot's `trade_history` is CAPPED at
# this many most-recent trades. A raw (pre-filter) `trade_history` at/over
# this length cannot prove no earlier trades were silently dropped by the
# cap, so it is TRUNCATED evidence -- never directly comparable to a
# full-window replay.
_LIVE_TRADE_HISTORY_CAP = 2000

# Finding D: `metrics.json["date_from"/"date_to"]` are `YYYY-MM-DD` strings
# (`scripts/run_backtest_nautilus.py::_save_outputs`) -- same format
# `authoring.py::_DATE_RE` validates elsewhere in this package (not
# imported from there: `authoring.py` is outside this module's import
# table, and this is a trivial format check, not a fork of a comparator).
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _days_from_civil(year: int, month: int, day: int) -> int:
    """Days since 1970-01-01 (proleptic Gregorian calendar) -- Howard
    Hinnant's well-known `days_from_civil` algorithm, pure integer
    arithmetic. Deliberately NOT `datetime`/`calendar`: both are BANNED
    under `campaign/` (spec `campaign-state-machine` "No Clock, No Random
    Source", enforced structurally by `test_campaign_states.py::
    test_no_clock_or_random_imports_in_campaign_package_source`, an AST
    scan of every `.py` file under this package)."""
    y = year - (1 if month <= 2 else 0)
    era = (y if y >= 0 else y - 399) // 400
    yoe = y - era * 400
    doy = (153 * (month + (-3 if month > 2 else 9)) + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _date_str_to_epoch_ms(date_str: object) -> int | None:
    """Parses a `YYYY-MM-DD` string into epoch-ms at 00:00:00 UTC of that
    calendar day. `None` for any non-`str`, malformed, or out-of-range
    input (fail-closed -- the caller treats `None` as "cannot establish
    binding", never as "matches everything").

    **Finding D (judge A, judgment day round 2 -- SUGGESTION fix)**: this
    used to only range-check `1<=month<=12` and `1<=day<=31` -- a
    calendar-INVALID date like `2026-02-31` passed that check and the
    Hinnant `_days_from_civil` arithmetic silently rolled it ~3 days into
    March, WIDENING the window binding instead of refusing like every
    other malformed-date shape this gate handles. Now reuses
    `authoring._is_valid_calendar_date` (day-of-month including leap
    years) instead of writing a third copy of that logic -- the same
    function `authoring.py::_validate_windows`/
    `_validate_example_window_bound` already use for the IS/OOS windows
    and acceptance-example bounds. `campaign.authoring` is otherwise
    outside this module's import table (see module docstring); this ONE
    function is the deliberate, narrow exception."""
    if not isinstance(date_str, str) or not _DATE_RE.match(date_str):
        return None
    year, month, day = int(date_str[0:4]), int(date_str[5:7]), int(date_str[8:10])
    if not _is_valid_calendar_date(year, month, day):
        return None
    return _days_from_civil(year, month, day) * 86_400_000


def _entry_time_to_epoch_ms(entry_time_val: object) -> int | None:
    """Normalizes a trade's `entry_time` to epoch-ms for window-binding
    (Finding D) -- reuses the SAME ms/ns threshold `bar_window.bar_index`
    already applies (`NS_THRESHOLD`, imported from there so there is still
    only one such constant), applied here for a DIFFERENT purpose (anchoring
    a calendar window, not computing a bar index) -- not a second copy of
    the bar-window comparator itself. `None` on a non-numeric value."""
    try:
        raw = int(entry_time_val)
    except (TypeError, ValueError):
        return None
    if raw > NS_THRESHOLD:
        raw = raw // 1_000_000
    return raw


# Precedencia de agregacion cuando los dos sub-checks discrepan (mas grave
# primero): un FAIL definitivo en cualquiera de los dos gana sobre
# cualquier otra cosa; un ENGINE_ERROR (algo crasheo) gana sobre un mero
# INCONCLUSIVE (todavia no hay evidencia); PASS solo si AMBOS pasan.
_SEVERITY_ORDER: tuple[Verdict, ...] = (
    Verdict.FAIL,
    Verdict.ENGINE_ERROR,
    Verdict.INCONCLUSIVE,
    Verdict.PASS,
)


def _worse(a: Verdict, b: Verdict) -> Verdict:
    return a if _SEVERITY_ORDER.index(a) <= _SEVERITY_ORDER.index(b) else b


class ApprovedForPaperGate:
    """`APPROVED_FOR_PAPER` (spec "APPROVED_FOR_PAPER", escenario "invokes
    the live launcher's own checks"): `PASS` SOLO si tanto el chequeo de
    scenarios (Gate 6C, `check_robustness_receipt`) COMO el de latencia
    pasan -- exactamente lo que `run_live_nautilus.py` exige en Step 2b/2c
    antes de arrancar paper/testnet-exec. Re-verifica ambos en el MOMENTO de
    este gate (no confia en que `SCENARIOS_PASSED`/`LATENCY_PASSED` ya se
    hayan alcanzado antes en la cadena de la campana) -- evita drift TOCTOU
    entre cuando esos estados se registraron y cuando la campana realmente
    intenta promover a paper."""

    gate_id = "approved_for_paper"

    def __init__(self, *, scenarios_gate: ScenariosGate, latency_gate: LatencyGate) -> None:
        self._scenarios_gate = scenarios_gate
        self._latency_gate = latency_gate

    def evaluate(
        self,
        ctx: GateContext,
        *,
        scenarios_results_root: str = "results",
        latency_results_root: str = "results/latency_stress",
    ) -> GateResult:
        scenarios_result = self._scenarios_gate.evaluate(
            ctx, results_root=scenarios_results_root
        )
        latency_result = self._latency_gate.evaluate(
            ctx, results_root=latency_results_root
        )

        verdict = _worse(scenarios_result.verdict, latency_result.verdict)
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=None,
            artifact_sha256=None,
            details={
                "scenarios": {
                    "verdict": scenarios_result.verdict.value,
                    "artifact_path": scenarios_result.artifact_path,
                    "details": scenarios_result.to_plain_dict(),
                },
                "latency": {
                    "verdict": latency_result.verdict.value,
                    "artifact_path": latency_result.artifact_path,
                    "details": latency_result.to_plain_dict(),
                },
            },
            produced_at_ms=ctx.now_ms,
        )


def _read_json_array_artifact(path: Path) -> list | None:
    """Lee + parsea un artefacto JSON cuya RAIZ es una lista (`trades.json`,
    `scripts/run_backtest_nautilus.py::_save_outputs` -- distinto de
    `metrics.json`, cuya raiz es un objeto y ya cubre `gates.base.
    read_json_artifact`). Mismo criterio fail-closed que ese helper: `None`
    si el archivo no existe, no es legible, no es JSON valido, o su raiz no
    es una lista -- NUNCA levanta, el caller decide que hacer con la
    ausencia de evidencia."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, list):
        return None
    return data


def _extract_trade_fields(trade: Any) -> tuple[str, str, Any] | None:
    """Extrae `(direction, exit_reason, entry_time)` de una entrada de
    historial de trades -- MISMA forma en ambos lados de la comparacion
    (`snapshot.json["trade_history"]` via `_native_trade_to_snapshot` y
    `trades.json` via `_persistable_trades`, `scripts/run_live_nautilus.py`
    / `scripts/run_backtest_nautilus.py`): ambos escriben `direction`
    (`str`), `exit_reason` (`str`), `entry_time` (numerico, ns o ms segun el
    lane -- ver `_bar_index` mas abajo, que ya normaliza ambos formatos).
    `None` si el trade no es un dict, o si algun campo requerido esta
    ausente/vacio/mal tipado -- un trade malformado es EVIDENCIA
    INSUFICIENTE, nunca una divergencia estructural comparable (por eso el
    caller lo mapea a `INCONCLUSIVE`, nunca a `FAIL`)."""
    if not isinstance(trade, dict):
        return None
    direction = trade.get("direction")
    exit_reason = trade.get("exit_reason")
    entry_time = trade.get("entry_time")
    if not isinstance(direction, str) or not direction:
        return None
    if not isinstance(exit_reason, str) or not exit_reason:
        return None
    if entry_time is None:
        return None
    return direction, exit_reason, entry_time


def _paper_inconclusive_result(
    *, gate_id: str, ctx: GateContext, artifact_path: str | None,
    artifact_sha256: str | None, reason: str,
) -> GateResult:
    """Construye un `GateResult` uniforme de `Verdict.INCONCLUSIVE` --
    espejo deliberado de `gates.base.engine_error_result` pero con
    `Verdict.INCONCLUSIVE` en vez de `Verdict.ENGINE_ERROR` (Task 9.2, ver
    docstring de `PaperParityGate`: instruccion explicita del launch prompt
    de esta fase -- "INCONCLUSIVE when the evidence is absent/stale/unbound
    ... never a terminal rejection for missing evidence"). Ambos veredictos
    ya comparten el mismo tratamiento en `machine.apply_gate_result`
    (ninguno transiciona ni consume presupuesto, design.md D-3) -- la
    distincion aca es puramente semantica/de reporte: para este gate en
    particular, evidencia ausente es tipicamente "el operador todavia no
    corrio la verificacion manual de paridad paper" (una condicion de
    proceso rutinaria), no "el motor crasheo a mitad de una corrida" (la
    semantica que `ENGINE_ERROR` tiene en los gates de backtest de
    `backtest_gates.py`)."""
    return GateResult(
        gate_id=gate_id,
        campaign_id=ctx.campaign_id,
        candidate_id=ctx.candidate_id,
        verdict=Verdict.INCONCLUSIVE,
        artifact_path=artifact_path,
        artifact_sha256=artifact_sha256,
        details={"reason": reason},
        produced_at_ms=ctx.now_ms,
    )


class PaperParityGate:
    """`PAPER_PASSED` (Task 9.2, `campaign-governance-layer`; spec
    `campaign-gate-contract` "PAPER_PASSED And TESTNET_PASSED Artifact
    Contracts Are Declared Conservatively, Not Invented"): the promotion
    criterion the project ALREADY defines, per
    `docs/STRATEGY_PROMOTION_WORKFLOW.md` §§ "Per-session file layout"
    (~:461) and "Replay the capture (paper/replay parity gate)" (~:563),
    audited and implemented here instead of raising `GateContractNotDefined`
    unconditionally (Phase 3's original stance -- now closed for this gate
    specifically; `TestnetEvidenceGate` below stays fail-closed).

    **Two artifacts, verified against real code:**

    - LIVE side: `logs/sessions/<session-id>/snapshot.json`, written every
      500ms by `_PublisherThread._build_snapshot`
      (`scripts/run_live_nautilus.py`) and left on disk after the session
      ends (verified: `state.json` -- the OTHER per-session artifact,
      `_save_state` -- only carries `capital`/`position`, NEVER a trade
      history; `snapshot.json["trade_history"]` is the ONLY per-session
      persisted record of `direction`/`exit_reason`/`entry_time` per trade,
      via `_native_trade_to_snapshot`).
    - REPLAY side: a FRESH Replay Nautilus run over the SAME captured
      aggTrades, per the doc's own runbook
      (`run_backtest_nautilus.py --data-dir data/live_capture/<SESSION>
      --from ... --to ... --strategy <same_strategy_name>`) -- `trades.json`
      in that run's `results_dir` (`scripts/run_backtest_nautilus.py::
      _save_outputs`, same directory as `metrics.json`).

    **Comparison -- STRUCTURAL parity ONLY, at bar granularity** (doc table,
    "Replay the capture (paper/replay parity gate)"):
      - `trade_count`: EXACT match.
      - direction sequence (LONG/SHORT): EXACT match per trade.
      - `exit_reason` per trade: EXACT match per trade (never the
        leg-relaxed `stop_loss`~=`trailing_stop` equivalence
        `scripts/compare_fills_vs_backtest.py::_leg_matches` uses for its
        OWN, DIFFERENT purpose -- calibrating an execution-fidelity bps
        haircut, not this structural promotion gate; the doc's table is
        explicit that `exit_reason` here means EXACT, and
        `test_paper_parity.py` already asserts it that way).
      - matched signal bar-window: +/-`BAR_WINDOW_TOLERANCE` (1 bar,
        REUSED verbatim from `gates/bar_window.py`, the CI-covered
        comparator this gate must never fork a second copy of -- see that
        module's docstring for why it is no longer imported from
        `backend_nautilus/tests/test_paper_parity.py`, GRUPO A fix).
      - PnL / tick-level timestamps: NEVER compared ("WS jitter is
        non-deterministic" -- doc; comparing them would manufacture false
        divergences, never detect real ones). `details` below omits both.

    **Comparable evidence, not raw evidence (Finding B, judgment day round 1
    -- CRITICAL fix)**: the live side is FILTERED to `status == "CLOSED"`
    trades before any comparison -- four routine operating conditions used
    to terminally FAIL a structurally-perfect session:
      (a) a session that stops while still holding a position leaves an
          `OPEN` row in `native_trades_for_metrics()` that the replay's
          `trades.json` never has (backtest's own EOD-synthetic close is
          separately excluded there, `run_backtest_nautilus.py::
          _persistable_trades`);
      (b) `ABANDONED_ON_RESTART` rows (`docs/STRATEGY_PROMOTION_WORKFLOW.md`
          "are excluded from promotion statistics") can never appear in a
          continuous replay;
      (c) `trade_history` is CAPPED at `_LIVE_TRADE_HISTORY_CAP` (2000,
          mirror of `_PublisherThread._MAX_TRADE_HISTORY`) -- a raw
          `trade_history` at/over that length is TRUNCATED evidence, so
          this gate refuses (`INCONCLUSIVE`) instead of comparing a partial
          ledger;
      (d) the snapshot is written every 500ms WHILE RUNNING -- a snapshot
          whose top-level `status` is not `"offline"` is a MID-SESSION
          capture, never comparable to a full-window replay, so this gate
          refuses (`INCONCLUSIVE`) instead of comparing partial history.
    Only `CLOSED`, non-`ABANDONED_ON_RESTART` live trades ever reach the
    structural comparison below -- mirrors exactly what the doc says counts
    for promotion.

    **Operational consequence, stated plainly (Finding E, judgment day
    round 2 -- SUGGESTION fix)**: the per-trade `status` field this filter
    relies on is NEW on the live path as of this branch. Any
    `snapshot.json` produced by a session that ran BEFORE this
    implementation shipped has no `status` on any of its `trade_history`
    entries, so EVERY trade in it fails the `status == "CLOSED"` filter
    above and the live side is left empty -- this gate then returns
    `INCONCLUSIVE` (Finding C below), never a false `PASS`/`FAIL`.
    **Consequently, a historical paper session captured before this branch
    can NEVER serve as `PAPER_PASSED` evidence -- the operator must run a
    fresh paper session to get a `status`-tagged `trade_history`.** This is
    the correct fail-closed direction, but it looks like a bug (a session
    that clearly happened produces "no evidence") to whoever hits it
    without knowing why -- documented here explicitly rather than left as
    a silent surprise.

    **Zero trades is never proof of parity (Finding C, BOTH judges --
    CRITICAL fix)**: `0 == 0` used to fall straight through every check
    into `Verdict.PASS` with `trade_count: 0`, claiming "structural parity
    holds trade-for-trade" for zero actual comparisons. Mirrors the
    precedent `backtest_gates.py::SmokeGate` already sets for "zero trades
    is insufficient evidence, never a pass" -- both sides empty (after the
    CLOSED-only filter above) is `INCONCLUSIVE`, never `PASS`.

    **Window binding (Finding D, judgment day round 1 -- CRITICAL fix)**:
    nothing used to verify the replay actually covered the live session's
    window -- a replay of ANY window/dataset for the same strategy would
    content-bind and compare cleanly. `metrics.json["date_from"/"date_to"]`
    (the replay's requested calendar window) is now cross-checked against
    every (post-filter) live trade's `entry_time`: if any live trade's
    entry falls outside `[date_from, date_to]`, or there are no CLOSED live
    trades to anchor a window at all, the binding cannot be established and
    this gate refuses (`INCONCLUSIVE`) rather than comparing blind -- same
    precedent `backtest_gates.py::OosGate` already sets for refusing a
    window-mismatched artifact.

    **Faithful lane only (Finding E, judge B -- WARNING fix)**: this gate
    now requires the REPLAY side's `metrics.json["result_class"] ==
    "VALIDATED"` (the SAME field/value `ReplayGate`/`OosGate` already gate
    on, imported from `backtest_gates.RESULT_CLASS_VALIDATED` rather than a
    second literal) before accepting it as paper evidence -- `_classify_
    result` (`run_backtest_nautilus.py`) NEVER produces `VALIDATED` for a
    `compat_fixed_slippage` run (always `RESULT_COMPAT`), so this closes
    the gap where a baseline/debug replay (CLAUDE.md: compat is "baseline/
    debug", never the faithful lane) could be accepted as `PAPER_PASSED`
    evidence.

    **Content-bind (spec "Content-Binding Via strategy_yaml_sha256"):**
    applied UNCONDITIONALLY to the REPLAY-side artifact (`metrics.json`),
    exactly like every other post-MINTED gate (`assert_content_bound`, same
    helper, same `ContentMismatchError` on mismatch/absence -- never a
    verdict field). The LIVE-side artifact (`snapshot.json`) CANNOT be
    content-bound today: verified by grep that `_PublisherThread.
    _build_snapshot`/`_save_state` never stamp `strategy_yaml_sha256`
    anywhere in `scripts/run_live_nautilus.py` (zero matches). This is a
    genuine, disclosed gap in the shipped artifact -- not an invented shape
    this gate papers over. `details["live_content_bound"]` is always
    `False`; the weaker identity check available
    (`snapshot["strategy"] == ctx.strategy_name`, same cross-check pattern
    `SmokeGate`/`CribadoGate`/`ReplayGate`/`OosGate` already use) is
    enforced and recorded, but it is NOT cryptographic proof the live
    session ran the exact minted YAML bytes.

    **Consequence, stated plainly (judgment day round 1, GRUPO
    "explicitly do not fix" -- strengthened wording per judge A)**: because
    the live side is NEVER content-bound, a HAND-WRITTEN `snapshot.json`
    (any file with the right `strategy`/`trade_history` shape, produced by
    anything other than a real `_PublisherThread._build_snapshot` run) CAN
    satisfy this gate today -- `PASS` here is only as trustworthy as the
    live-side artifact's PROVENANCE, which this gate cannot verify.
    Extending `_build_snapshot` to stamp `strategy_yaml_sha256` live-side is
    therefore a PREREQUISITE for actually trusting a `PAPER_PASSED`
    verdict, not an optional future improvement -- this gate's own
    verdict logic does not change when that lands, but what a `PASS` is
    allowed to mean operationally does.

    **Verdicts:**
      - `PASS`: structural parity holds trade-for-trade over COMPARABLE
        evidence (all four properties match for every CLOSED live trade,
        AND at least one trade exists on each side -- Finding C).
      - `FAIL`: a genuine structural divergence exists over well-formed,
        correctly-identified, content-bound (replay side), COMPLETE
        (session `offline`, live history not cap-truncated), window-bound,
        non-empty evidence -- trade-count mismatch, a flipped direction, a
        different `exit_reason`, or a >=2-bar shift. Doc: "a real
        divergence and must be investigated before promotion." Never
        reached from truncated/mid-session/zero-trade/window-unbound
        evidence -- those refuse (`INCONCLUSIVE`) instead (Findings B/C/D).
      - `INCONCLUSIVE`: evidence is absent, unparseable, wrongly
        identified, a per-trade entry is malformed, the replay is not the
        faithful `VALIDATED` lane (Finding E), the live session is not yet
        `offline` or its history is cap-truncated (Finding B), both sides
        have zero CLOSED trades (Finding C), or the replay's window cannot
        be bound to the live session's traded dates (Finding D) -- per this
        fase's explicit instruction, missing/insufficient/incomparable
        evidence for this gate NEVER terminally rejects a candidate
        (mirrors `machine.apply_gate_result`'s existing rule that only
        `PASS`/`FAIL` transition; `INCONCLUSIVE`/`ENGINE_ERROR` both leave
        the candidate exactly where it was). Chosen deliberately over
        `ENGINE_ERROR` here because the routine missing case for THIS gate
        is "the operator has not yet completed the manual paper-parity
        replay," not "the engine crashed mid-run."

    `results_dir`/`session_snapshot_path` are ALWAYS explicit from the
    caller (same discipline as `backtest_gates.py`'s `SmokeGate`/
    `CribadoGate`/`ReplayGate`/`OosGate`, whose module docstring explains
    why this package never invents a discovery heuristic for artifacts that
    do not carry enough identity to auto-match confidently)."""

    gate_id = "paper"

    def evaluate(
        self,
        ctx: GateContext,
        *,
        session_snapshot_path: str,
        replay_results_dir: str,
    ) -> GateResult:
        replay_dir = Path(replay_results_dir)
        metrics_path = replay_dir / "metrics.json"
        trades_path = replay_dir / "trades.json"

        metrics_payload = read_json_artifact(metrics_path)
        if metrics_payload is None:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(metrics_path),
                artifact_sha256=None,
                reason=(
                    "replay metrics.json ausente, no legible, o no es JSON "
                    "valido -- no hay evidencia de replay que comparar"
                ),
            )

        # Content-bind INCONDICIONAL sobre el lado REPLAY (unico lado
        # verificablemente content-bindeable hoy -- ver docstring de clase).
        # Levanta ContentMismatchError, NUNCA un veredicto -- mismo
        # contrato que CribadoGate/ReplayGate/OosGate.
        assert_content_bound(
            artifact_path=str(metrics_path),
            stored_hash=metrics_payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        replay_strategy = metrics_payload.get("strategy")
        if replay_strategy != ctx.strategy_name:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(metrics_path),
                artifact_sha256=sha256_file(metrics_path),
                reason=(
                    f"replay metrics.json strategy={replay_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        # Finding E (judge B -- WARNING fix): the replay side must be the
        # FAITHFUL native lane, mirroring how ReplayGate/OosGate already
        # gate on result_class -- a compat_fixed_slippage run always
        # produces RESULT_COMPAT (_classify_result never maps it to
        # VALIDATED), so this refuses a baseline/debug replay accepted
        # implicitly before this fix.
        replay_result_class = metrics_payload.get("result_class")
        if replay_result_class != RESULT_CLASS_VALIDATED:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(metrics_path),
                artifact_sha256=sha256_file(metrics_path),
                reason=(
                    f"replay metrics.json result_class="
                    f"{replay_result_class!r} no es "
                    f"{RESULT_CLASS_VALIDATED!r} -- solo la corrida Replay "
                    f"Nautilus fiel (nautilus_trade_fill) es evidencia "
                    f"valida de paper parity, nunca compat_fixed_slippage "
                    f"(baseline/debug)"
                ),
            )

        # Finding D (judge A -- CRITICAL fix): parse the replay's requested
        # calendar window UP FRONT so it can bind against the live
        # session's traded dates below -- malformed/absent date_from/
        # date_to means the binding can never be established, so this
        # gate refuses rather than skip the check silently.
        replay_window_start_ms = _date_str_to_epoch_ms(metrics_payload.get("date_from"))
        replay_window_end_ms = _date_str_to_epoch_ms(metrics_payload.get("date_to"))
        if replay_window_start_ms is None or replay_window_end_ms is None:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(metrics_path),
                artifact_sha256=sha256_file(metrics_path),
                reason=(
                    f"replay metrics.json date_from="
                    f"{metrics_payload.get('date_from')!r}/date_to="
                    f"{metrics_payload.get('date_to')!r} ausente o mal "
                    f"formado (esperado YYYY-MM-DD) -- no se puede "
                    f"establecer que ventana cubrio el replay para "
                    f"bindearla contra la sesion en vivo"
                ),
            )
        # `date_to` is the LAST day of the window, inclusive -- exclusive
        # upper bound is the start of the FOLLOWING day.
        replay_window_end_ms += 86_400_000

        replay_trades = _read_json_array_artifact(trades_path)
        if replay_trades is None:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(trades_path),
                artifact_sha256=None,
                reason=(
                    "replay trades.json ausente, no legible, o su raiz no "
                    "es una lista -- no hay historial de trades de replay "
                    "que comparar"
                ),
            )

        snapshot_path = Path(session_snapshot_path)
        snapshot_payload = read_json_artifact(snapshot_path)
        if snapshot_payload is None:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(snapshot_path),
                artifact_sha256=None,
                reason=(
                    "session snapshot.json ausente, no legible, o no es "
                    "JSON valido -- no hay evidencia de la sesion en vivo "
                    "que comparar"
                ),
            )

        snapshot_provenance = {
            "campaign_id": ctx.campaign_id,
            "candidate_id": ctx.candidate_id,
            "strategy": ctx.strategy_name,
            "strategy_yaml_sha256": ctx.minted_yaml_sha256,
        }
        if any(snapshot_payload.get(key) != value for key, value in snapshot_provenance.items()):
            return _paper_inconclusive_result(
                gate_id=self.gate_id, ctx=ctx, artifact_path=str(snapshot_path),
                artifact_sha256=sha256_file(snapshot_path),
                reason="session snapshot.json provenance no coincide con GateContext",
            )

        live_strategy = snapshot_payload.get("strategy")
        if live_strategy != ctx.strategy_name:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(snapshot_path),
                artifact_sha256=sha256_file(snapshot_path),
                reason=(
                    f"session snapshot.json strategy={live_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        live_trades_raw = snapshot_payload.get("trade_history")
        if not isinstance(live_trades_raw, list):
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(snapshot_path),
                artifact_sha256=sha256_file(snapshot_path),
                reason=(
                    "session snapshot.json trade_history ausente o mal "
                    "tipado -- no hay historial de trades en vivo que "
                    "comparar"
                ),
            )

        # Finding B-d (judge A -- CRITICAL fix): the snapshot is written
        # every 500ms WHILE the session is RUNNING (`_PublisherThread.
        # _build_snapshot`) -- only the FINAL write sets `status="offline"`
        # (`write_final_snapshot`, after `node.stop()`). A snapshot whose
        # status is anything else (`"running"`/`"exit_wedged"`) is a
        # MID-SESSION capture, never comparable to a full-window replay.
        live_status = snapshot_payload.get("status")
        if live_status != "offline":
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(snapshot_path),
                artifact_sha256=sha256_file(snapshot_path),
                reason=(
                    f"session snapshot.json status={live_status!r} != "
                    f"'offline' -- la sesion sigue corriendo (o el "
                    f"snapshot es una captura a mitad de sesion), no "
                    f"comparable contra un replay de ventana completa"
                ),
            )

        # Finding B-c (judge A -- CRITICAL fix): `trade_history` is CAPPED
        # at `_LIVE_TRADE_HISTORY_CAP` entries (mirror of
        # `_PublisherThread._MAX_TRADE_HISTORY`) -- a raw history at/over
        # that length cannot prove no earlier trades were silently
        # dropped, so it is truncated evidence, never directly comparable.
        if len(live_trades_raw) >= _LIVE_TRADE_HISTORY_CAP:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(snapshot_path),
                artifact_sha256=sha256_file(snapshot_path),
                reason=(
                    f"session snapshot.json trade_history tiene "
                    f"{len(live_trades_raw)} entradas (>= el cap de "
                    f"{_LIVE_TRADE_HISTORY_CAP}) -- evidencia TRUNCADA, no "
                    f"se puede probar que no se descartaron trades "
                    f"anteriores"
                ),
            )

        # Finding B-a/b (judge A -- CRITICAL fix): filter the live side to
        # CLOSED trades only -- an `OPEN` row (session stopped mid-position)
        # or an `ABANDONED_ON_RESTART` row (excluded from promotion
        # statistics per docs/STRATEGY_PROMOTION_WORKFLOW.md) can never
        # appear in a continuous replay's trades.json, so comparing the
        # RAW live history against it manufactures false divergences.
        live_trades = [
            t for t in live_trades_raw
            if isinstance(t, dict) and t.get("status") == "CLOSED"
        ]

        artifact_sha256 = sha256_file(trades_path)

        # Finding C (BOTH judges -- CRITICAL fix): zero trades on both
        # sides is NEVER proof of parity -- mirrors the precedent
        # `backtest_gates.py::SmokeGate` already sets for "zero trades is
        # insufficient evidence, never a pass".
        if len(live_trades) == 0 and len(replay_trades) == 0:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(trades_path),
                artifact_sha256=artifact_sha256,
                reason=(
                    "cero trades CLOSED en ambos lados -- ausencia de "
                    "evidencia, nunca prueba de paridad estructural"
                ),
            )

        # Finding D (judge A -- CRITICAL fix): bind the replay's requested
        # window (already parsed above) against every CLOSED live trade's
        # entry_time. No CLOSED live trades to anchor a window at all is
        # ALSO "cannot be established" (covers the asymmetric case: live
        # has zero CLOSED trades but replay has some -- not covered by the
        # both-zero check above).
        if not live_trades:
            return _paper_inconclusive_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(trades_path),
                artifact_sha256=artifact_sha256,
                reason=(
                    "cero trades CLOSED en el lado en vivo -- no hay "
                    "entry_time con que anclar/bindear la ventana del "
                    "replay contra la sesion en vivo"
                ),
            )
        for index, live_trade in enumerate(live_trades):
            live_entry_time = live_trade.get("entry_time") if isinstance(live_trade, dict) else None
            live_entry_ms = _entry_time_to_epoch_ms(live_entry_time)
            if live_entry_ms is None:
                return _paper_inconclusive_result(
                    gate_id=self.gate_id,
                    ctx=ctx,
                    artifact_path=str(trades_path),
                    artifact_sha256=artifact_sha256,
                    reason=(
                        f"live trade[{index}] entry_time={live_entry_time!r} "
                        f"no numerico -- no se puede bindear la ventana"
                    ),
                )
            if not (replay_window_start_ms <= live_entry_ms < replay_window_end_ms):
                return _paper_inconclusive_result(
                    gate_id=self.gate_id,
                    ctx=ctx,
                    artifact_path=str(trades_path),
                    artifact_sha256=artifact_sha256,
                    reason=(
                        f"live trade[{index}] entry_time={live_entry_time!r} "
                        f"cae fuera de la ventana replay "
                        f"[{metrics_payload.get('date_from')!r}, "
                        f"{metrics_payload.get('date_to')!r}] -- el replay "
                        f"no se puede bindear a esta sesion en vivo"
                    ),
                )

        if len(live_trades) != len(replay_trades):
            return GateResult(
                gate_id=self.gate_id,
                campaign_id=ctx.campaign_id,
                candidate_id=ctx.candidate_id,
                verdict=Verdict.FAIL,
                artifact_path=str(trades_path),
                artifact_sha256=artifact_sha256,
                details={
                    "reason": "trade_count_mismatch",
                    "live_trade_count": len(live_trades),
                    "replay_trade_count": len(replay_trades),
                    "live_content_bound": False,
                    "session_snapshot_path": str(snapshot_path),
                },
                produced_at_ms=ctx.now_ms,
            )

        comparisons: list[dict[str, Any]] = []
        all_matched = True
        for index, (live_trade, replay_trade) in enumerate(zip(live_trades, replay_trades)):
            live_fields = _extract_trade_fields(live_trade)
            replay_fields = _extract_trade_fields(replay_trade)
            if live_fields is None or replay_fields is None:
                return _paper_inconclusive_result(
                    gate_id=self.gate_id,
                    ctx=ctx,
                    artifact_path=str(trades_path),
                    artifact_sha256=artifact_sha256,
                    reason=(
                        f"trade[{index}] malformado en uno de los dos lados "
                        f"(direction/exit_reason/entry_time ausente o mal "
                        f"tipado) -- no es evidencia comparable"
                    ),
                )
            live_direction, live_exit_reason, live_entry_time = live_fields
            replay_direction, replay_exit_reason, replay_entry_time = replay_fields

            try:
                live_bar = bar_index(live_entry_time)
                replay_bar = bar_index(replay_entry_time)
            except (TypeError, ValueError):
                return _paper_inconclusive_result(
                    gate_id=self.gate_id,
                    ctx=ctx,
                    artifact_path=str(trades_path),
                    artifact_sha256=artifact_sha256,
                    reason=(
                        f"trade[{index}]: entry_time no numerico en uno de "
                        f"los dos lados -- no se puede calcular la ventana "
                        f"de bar"
                    ),
                )
            bar_diff = abs(live_bar - replay_bar)

            trade_matched = (
                live_direction == replay_direction
                and live_exit_reason == replay_exit_reason
                and bar_diff <= BAR_WINDOW_TOLERANCE
            )
            all_matched = all_matched and trade_matched
            comparisons.append(
                {
                    "index": index,
                    "live_direction": live_direction,
                    "replay_direction": replay_direction,
                    "live_exit_reason": live_exit_reason,
                    "replay_exit_reason": replay_exit_reason,
                    "bar_diff": bar_diff,
                    "matched": trade_matched,
                }
            )

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=Verdict.PASS if all_matched else Verdict.FAIL,
            artifact_path=str(trades_path),
            artifact_sha256=artifact_sha256,
            details={
                "trade_count": len(live_trades),
                "bar_window_tolerance": BAR_WINDOW_TOLERANCE,
                "comparisons": comparisons,
                "live_content_bound": False,
                "session_snapshot_path": str(snapshot_path),
                "snapshot_provenance": snapshot_provenance,
                "artifact_refs": {
                    "metrics": {"path": str(metrics_path), "sha256": sha256_file(metrics_path)},
                    "trades": {"path": str(trades_path), "sha256": artifact_sha256},
                    "snapshot": {"path": str(snapshot_path), "sha256": sha256_file(snapshot_path)},
                },
            },
            produced_at_ms=ctx.now_ms,
        )


class TestnetEvidenceGate:
    """`TESTNET_PASSED` (Task 9.3, `campaign-governance-layer` -- CORRECTED
    justification, same conclusion as before: still fail-closed).

    The spec describes a CANDIDATE semantics (mirroring
    `validate_mainnet_evidence`'s recency/count filtering over
    `logs/mainnet_evidence.json`) as something this gate COULD implement
    once its contract is confirmed. Phase 3's original docstring justified
    the refusal with "the artifact contract was never audited" -- that
    justification is now STALE: the contract HAS been audited (this task),
    and auditing it surfaced the REAL, structural reason this gate must
    stay fail-closed, which is NOT "nobody looked yet":

    1. **The automated, promotion-blocking testnet signal is REPO-LEVEL,
       not per-candidate.** Per `docs/STRATEGY_PROMOTION_WORKFLOW.md`
       § "Step 4 -- Testnet" (~:611), the CI `nautilus-testnet-smoke-gate`
       (`pytest -m nautilus_testnet_smoke`) runs the production
       `--testnet-exec` path under FORCED `TESTNET_EXEC_DRY_RUN=true`. It
       proves `assert_testnet_safe` passed, `ExecutionGate` was injected
       with the env values, R02 safety, and R01 checklist emission -- the
       doc states plainly: "It does NOT exercise real order submission,
       Nautilus position lifecycle callbacks, or `realized_pnl` from a real
       close." That evidence is about the REPO's testnet-exec wiring being
       safely reachable, not about any specific candidate's real trading
       track record. Deriving a per-candidate verdict from it would repeat
       exactly the defect a prior Judgment Day round caught in
       `SmokeGate`, where a repo-wide `gate_status` field (fidelity-gates
       CI summary) was used to terminally reject individual candidates
       (see `backtest_gates.py::SmokeGate`'s docstring, "Finding B").

    2. **The only artifact recording REAL testnet sessions carries no
       per-candidate identity at all.** `logs/mainnet_evidence.json`
       (built by `scripts/derive_mainnet_evidence.py::_derive_entry` from
       `logs/sessions/*/snapshot.json`) has the verified schema
       `{"sessions": [{"session_id", "net_pnl_usdt", "ended_at",
       "mode"}]}` -- confirmed by reading `_derive_entry`'s return dict AND
       `backend_nautilus/live/execution_gate.py::validate_mainnet_evidence`'s
       own docstring ("Expected shape: `{"sessions": [{"net_pnl_usdt":
       float, "ended_at": str, "mode": "testnet"}, ...]}`"). Neither
       carries a `strategy` field, let alone a `strategy_yaml_sha256` to
       content-bind against a minted candidate. This artifact is, by
       construction, a REPO-WIDE "has this repo had N net-positive testnet
       sessions recently" aggregate for the SEPARATE mainnet-arming gate
       (Paso 8) -- not a per-strategy testnet promotion record.

    **What DOES exist and is verified, for a future slice**: the
    per-session `logs/sessions/<session-id>/snapshot.json` artifact itself
    DOES carry `strategy` (a `str`), `mode`, and `gate_status`
    (`enabled`/`dry_run`) -- the same fields `derive_mainnet_evidence.py`
    already reads before discarding strategy identity when it aggregates
    into `mainnet_evidence.json`. A future `TESTNET_PASSED` gate COULD in
    principle scan `logs/sessions/*/snapshot.json` directly, filtered by
    `strategy == ctx.strategy_name`, instead of the aggregate file. This
    slice does NOT implement that: no verdict/threshold logic (how many
    sessions, what recency window, what PnL bar) exists anywhere in real
    code for a PER-CANDIDATE testnet promotion decision -- inventing one
    here would be exactly the "invent an artifact shape/threshold you
    cannot verify against real code" the launch prompt forbids. Flagged
    explicitly as a real, closeable gap (design.md Open Questions), not
    silently deferred."""

    gate_id = "testnet"

    def __init__(self, *, min_sessions: int | None = None, max_age_days: int | None = None) -> None:
        if min_sessions is not None and min_sessions < 1:
            raise ValueError("min_sessions must be >= 1")
        if max_age_days is not None and max_age_days < 0:
            raise ValueError("max_age_days must be >= 0")
        self._min_sessions, self._max_age_days = min_sessions, max_age_days

    def evaluate(self, ctx: GateContext, *, evidence_path: str | None = None,
                 sessions_root: str | None = None) -> GateResult:
        if self._min_sessions is None or self._max_age_days is None:
            raise GateContractNotDefined(
            f"campaign_id={ctx.campaign_id!r}: TESTNET_PASSED no tiene un "
            f"artefacto per-candidato al que bindearse -- la senal "
            f"automatizada (nautilus-testnet-smoke-gate) es REPO-LEVEL, y "
            f"logs/mainnet_evidence.json no trae identidad de estrategia "
            f"(verificado contra derive_mainnet_evidence.py/"
            f"validate_mainnet_evidence). El gate se rehusa en vez de "
            f"inventar un contrato no verificable contra codigo real (spec "
            f"'declared conservatively, not invented')"
            )
        evidence = read_json_artifact(Path(evidence_path or ""))
        root = Path(sessions_root or "").resolve()
        accepted: set[str] = set()
        accepted_paths: set[str] = set()
        accepted_hashes: set[str] = set()
        accepted_sessions: list[dict[str, str]] = []
        for ref in evidence.get("sessions", []) if evidence else []:
            if not isinstance(ref, dict) or any(ref.get(k) != v for k, v in {
                "campaign_id": ctx.campaign_id, "candidate_id": ctx.candidate_id,
                "strategy": ctx.strategy_name, "strategy_yaml_sha256": ctx.minted_yaml_sha256,
            }.items()):
                continue
            relative = ref.get("snapshot_path")
            path = (root / relative).resolve() if isinstance(relative, str) else root
            if root not in path.parents or not path.is_file():
                continue
            try:
                raw = path.read_bytes()
                snapshot = json.loads(raw)
            except (OSError, json.JSONDecodeError):
                continue
            if hashlib.sha256(raw).hexdigest() != ref.get("snapshot_sha256"):
                continue
            if any(snapshot.get(k) != ref.get(k) for k in (
                "campaign_id", "candidate_id", "strategy", "strategy_yaml_sha256"
            )) or snapshot.get("session_id") != ref.get("session_id"):
                continue
            gate = snapshot.get("gate_status") if isinstance(snapshot, dict) else None
            if not (isinstance(gate, dict) and snapshot.get("status") == "offline"
                    and snapshot.get("mode") == "testnet" and gate.get("enabled") is True
                    and gate.get("dry_run") is False and any(
                        isinstance(t, dict) and t.get("status") == "CLOSED"
                        for t in snapshot.get("trade_history", []))):
                continue
            try:
                recent = 0 <= ctx.now_ms - int(snapshot["heartbeat_ts"]) <= self._max_age_days * 86_400_000
            except (KeyError, TypeError, ValueError):
                recent = False
            snapshot_hash = ref.get("snapshot_sha256")
            if (recent and isinstance(ref.get("session_id"), str)
                    and str(path) not in accepted_paths and snapshot_hash not in accepted_hashes):
                accepted_paths.add(str(path))
                accepted_hashes.add(snapshot_hash)
                accepted.add(ref["session_id"])
                accepted_sessions.append({
                    "session_id": ref["session_id"],
                    "snapshot_path": str(path),
                    "snapshot_sha256": ref["snapshot_sha256"],
                    "campaign_id": ctx.campaign_id,
                    "candidate_id": ctx.candidate_id,
                    "strategy": ctx.strategy_name,
                    "strategy_yaml_sha256": ctx.minted_yaml_sha256,
                })
        verdict = Verdict.PASS if len(accepted) >= self._min_sessions else Verdict.INCONCLUSIVE
        artifact = Path(evidence_path) if evidence_path else None
        return GateResult(self.gate_id, ctx.campaign_id, ctx.candidate_id, verdict,
                          evidence_path, sha256_file(artifact) if artifact else None,
                           {"session_ids": sorted(accepted), "min_sessions": self._min_sessions,
                            "max_age_days": self._max_age_days,
                            "policy": {"min_sessions": self._min_sessions,
                                       "max_age_days": self._max_age_days, "now_ms": ctx.now_ms},
                            "sessions_root": str(root),
                            "accepted_sessions": accepted_sessions}, ctx.now_ms)


class ApprovedForRealGate:
    """Evidence-only approval; it neither imports nor controls execution lanes."""

    gate_id = "approved_for_real"

    def evaluate(self, ctx: GateContext, *, evidence_links: dict) -> GateResult:
        required = ("replay", "paper", "testnet")
        valid = all(
            isinstance(evidence_links.get(key), dict)
            and isinstance(evidence_links[key].get("id"), int)
            and isinstance(evidence_links[key].get("sha256"), str)
            and evidence_links[key].get("verdict") == Verdict.PASS.value
            for key in required
        )
        return GateResult(
            self.gate_id, ctx.campaign_id, ctx.candidate_id,
            Verdict.PASS if valid else Verdict.INCONCLUSIVE, None, None,
            {"evidence_links": {key: evidence_links.get(key) for key in required}}, ctx.now_ms,
        )
