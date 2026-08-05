"""`APPROVED_FOR_PAPER` gate + the `PAPER_PASSED`/`TESTNET_PASSED` fail-closed
seams (design.md D-5; spec `campaign-gate-contract`).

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

`PAPER_PASSED`/`TESTNET_PASSED`: per the spec ("PAPER_PASSED And
TESTNET_PASSED Artifact Contracts Are Declared Conservatively, Not
Invented") and the launch prompt's explicit instruction ("their artifact
contracts were never audited, so raise GateContractNotDefined rather than
inventing a shape"), both classes satisfy the `Gate` shape but refuse
UNCONDITIONALLY. This is deliberate, not a placeholder bug -- see
`GateContractNotDefined`'s docstring in `errors.py` and design.md's Open
Questions.

REGLA DE IMPORTS: `contracts`, `errors`, `gates.base`, `gates.analysis_gates`
-- NUNCA `backend_nautilus/backtest/`, `indicators/`, `signals/`,
`nautilus_trader`, ni `scripts/run_live_nautilus.py` directamente (ver
docstring de `analysis_gates.py` sobre por que ese script no se importa).
"""

from __future__ import annotations

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import GateContractNotDefined
from backend_nautilus.campaign.gates.analysis_gates import LatencyGate, ScenariosGate
from backend_nautilus.campaign.gates.base import GateContext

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


class PaperParityGate:
    """`PAPER_PASSED` (spec, "PAPER_PASSED And TESTNET_PASSED Artifact
    Contracts Are Declared Conservatively, Not Invented"): el mecanismo
    exacto de paridad paper (ladder Step 3) NO fue auditado a la misma
    profundidad que backtest/WFO/scenarios/latency en este slice. Satisface
    el shape del protocolo `Gate` pero SIEMPRE se rehusa -- `evaluate()`
    nunca produce un `GateResult`, solo levanta `GateContractNotDefined`.
    Item abierto explicito (design.md Open Questions), no un placeholder
    silencioso."""

    gate_id = "paper"

    def evaluate(self, ctx: GateContext) -> GateResult:
        raise GateContractNotDefined(
            f"campaign_id={ctx.campaign_id!r}: PAPER_PASSED no tiene un "
            f"contrato de artefacto confirmado en este slice -- el gate se "
            f"rehusa en vez de inventar una forma no verificada contra "
            f"codigo real (spec 'declared conservatively, not invented')"
        )


class TestnetEvidenceGate:
    """`TESTNET_PASSED` (spec, misma seccion que `PaperParityGate` arriba):
    la spec describe una semantica candidata (mirroring
    `validate_mainnet_evidence`'s recency/count filtering over
    `logs/mainnet_evidence.json`), pero el launch prompt de esta fase
    resuelve explicitamente la ambiguedad instruyendo a NO implementarla
    todavia -- "their artifact contracts were never audited, so raise
    GateContractNotDefined rather than inventing a shape". Se preserva la
    forma del protocolo `Gate` para cuando ese contrato se confirme, pero
    `evaluate()` se rehusa incondicionalmente HOY."""

    gate_id = "testnet"

    def evaluate(self, ctx: GateContext) -> GateResult:
        raise GateContractNotDefined(
            f"campaign_id={ctx.campaign_id!r}: TESTNET_PASSED no tiene un "
            f"contrato de artefacto confirmado en este slice -- el gate se "
            f"rehusa en vez de inventar una forma no verificada contra "
            f"codigo real (spec 'declared conservatively, not invented')"
        )
