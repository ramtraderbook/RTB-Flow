"""Canonical Nautilus-native indicator cache contract.

The cache stores event-time registry snapshots captured from Nautilus actors and
replays them for SCREENING-only strategy evaluation.  It is intentionally
physically separate from the legacy indicator cache and validates the full cache
key before any cached data is used.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import os
import pickle
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)



# Bump-discipline convention (WU2, cribado-cache-hardening): bump
# CACHE_SCHEMA_VERSION when you change snapshot SERIALIZATION,
# container-isolation semantics (snapshot_copy / isolate_containers), or the
# DayCache metadata schema (the fields assembled in save()/build_cache_nautilus.py).
# Do NOT bump for pure indicator-value changes — those are already covered by
# the hashed indicators/{general,orderflow,technical} directories (and the
# specific-file list below). This constant is folded into
# _compute_hash_for_backend_nautilus() so a bump forces a full Cribado
# rebuild, exactly like an indicator source change does.
#
# Surfaces that JUSTIFY a bump (none are covered by a hashed indicator file):
#   - snapshot_copy / isolate_containers (write-path defensive-copy semantics)
#   - CacheStorage.save serialization (the `data` dict shape, tuple arity,
#     metadata.setdefault(...) keys, schema_version/source fields)
#   - DayCache metadata assembly (the metadata block written in save() and
#     the warmup_days*/chunk_start_day/actor_plan keys build_cache_nautilus.py
#     assembles)
#   - _validate_snapshot_payload_structure's accepted payload shape
CACHE_SCHEMA_VERSION = 1
LEGACY_CODE_HASH_ALIASES = {"ed244264f188eb38": "671fa38ee0a9f268"}


def accepted_code_hashes(current: str) -> set[str]:
    """Accept the historical raw hash only for its exact normalized tree."""
    if not isinstance(current, str):
        return set()
    result = {current}
    if current in LEGACY_CODE_HASH_ALIASES:
        result.add(LEGACY_CODE_HASH_ALIASES[current])
    return result

def is_accepted_code_hash(current: str, candidate: object) -> bool:
    """Reject malformed stored hashes without raising."""
    return isinstance(candidate, str) and candidate in accepted_code_hashes(current)


CACHE_SOURCE_NAUTILUS_NATIVE = "nautilus_native"
CACHE_DIR_DEFAULT = Path("data/nautilus_indicator_cache/btcusdt_precise")
SCREENING_USAGE_MARKER = "SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED"
DEFAULT_ACTOR_PLAN_METADATA: dict[str, Any] = {
    "runtime_plan": "full_canonical",
    "plan_source": "actor_planner.full_actor_plan",
    "plan": {"actors": "all"},
}


def default_actor_plan_metadata() -> dict[str, Any]:
    """Return deterministic metadata for the canonical full actor plan."""
    try:
        from backend_nautilus.backtest.actor_planner import full_actor_plan

        return {
            "runtime_plan": "full_canonical",
            "plan_source": "actor_planner.full_actor_plan",
            "plan": full_actor_plan().to_metadata(),
        }
    except Exception:
        return dict(DEFAULT_ACTOR_PLAN_METADATA)


def imbalance_warmup_actor_plan_metadata(*, enabled: bool, lookback_days: int) -> dict[str, Any]:
    """Return cache-key metadata for optional Imbalance aggTrades warmup."""
    if enabled and lookback_days <= 0:
        raise ValueError("lookback_days must be > 0 when imbalance warmup is enabled")
    return {
        "enabled": bool(enabled),
        "lookback_days": int(lookback_days) if enabled else 0,
        "source": "aggTrades",
        "boundary": "timestamp<replay_start_ms",
    }


def actor_plan_with_imbalance_warmup(
    actor_plan: dict[str, Any],
    *,
    enabled: bool,
    lookback_days: int,
) -> dict[str, Any]:
    """Attach Imbalance warmup settings to actor-plan metadata when enabled."""
    if not enabled:
        return dict(actor_plan)
    metadata = dict(actor_plan)
    metadata["imbalance_warmup"] = imbalance_warmup_actor_plan_metadata(
        enabled=True,
        lookback_days=lookback_days,
    )
    return metadata


class CacheContractError(RuntimeError):
    """Base class for Nautilus-native cache contract failures."""


class CacheMissError(CacheContractError):
    """Requested Nautilus-native cache coverage is missing."""


class CacheStaleError(CacheContractError):
    """A cache artifact exists but its strict key/schema/source is stale."""


class CacheInvalidSnapshotError(CacheContractError):
    """A cache artifact cannot drive strategy evaluation boundaries."""


class CacheIntegrityError(CacheContractError):
    """Actor registration order changed; cached data must be rebuilt.

    Raised by check_integrity() (strict mode) when the engine_order_hash of a
    stored artifact does not match the current FULL_ACTOR_ORDER hash.  This
    prevents silently serving indicator values computed under a different actor
    dispatch order (e.g., a C1-class reorder fix).
    """


class CacheActorOrderError(CacheContractError):
    """The canonical actor registration order could not be resolved.

    Raised by ``_engine_order_hash()`` when importing or deriving
    ``FULL_ACTOR_ORDER`` from ``actor_planner`` fails for any reason.  Previously
    this failure was silently swallowed and degraded to a constant hash
    (``sha256(b"")``), which made unrelated cache entries collide on
    engine_order_hash and masked the real import/derivation failure.  Failing
    loud here surfaces the broken actor_planner import immediately instead of
    letting it manifest later as a confusing cache-key collision.
    """


class CacheDeadDayError(CacheContractError):
    """A cached day has bars but every published value is empty/None.

    WU5 (cribado-cache-hardening, CR-7 — semantic non-emptiness / aliveness
    gate). Raised when ``is_dead_day()`` returns True: the day has ONE OR
    MORE snapshots (bars DID close) but every snapshot's ``values`` is
    ``{}``/``None``-only — i.e. the replay ran but nothing usable was ever
    published (a total actor failure or wiring bug), as opposed to a
    genuinely empty day (zero snapshots — no bars closed, e.g. a real
    data-gap day, which is NOT dead — see ``is_dead_day()``'s docstring).

    Raised at BUILD time (``scripts/build_cache_nautilus.py``, before
    ``storage.save(...)`` — the artifact is never persisted) and at LOAD
    time (``CacheStorage.load_strict()``, so cache-mode evaluation never
    silently trusts a dead artifact that predates this gate or slipped
    through a build that didn't yet check it).
    """


@dataclass(frozen=True)
class CacheContext:
    """Resolved key context shared by builder and evaluator."""

    symbol: str
    code_hash: str
    actor_plan_hash: str
    execution_mode: str
    engine_order_hash: str  # Computed from FULL_ACTOR_ORDER; changes on any reorder
    actor_plan: dict[str, Any] = field(default_factory=default_actor_plan_metadata)


def _engine_order_hash() -> str:
    """Compute a stable hash of the canonical actor registration order.

    Uses ``FULL_ACTOR_ORDER`` from ``actor_planner`` as the single authoritative
    source.  Both the cache builder and the evaluator call this via
    ``resolve_nautilus_cache_context()``, so they always agree on the value.

    A change to FULL_ACTOR_ORDER (e.g., reordering FootprintActor before
    LevelRejectionActor) produces a different hash → different cache filename →
    old files treated as MISS → automatic rebuild without manual intervention.
    """
    try:
        from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

        payload = "|".join(FULL_ACTOR_ORDER).encode("utf-8")
    except Exception as exc:
        raise CacheActorOrderError(
            "Cannot resolve FULL_ACTOR_ORDER for cache key — actor_planner import "
            "failed; engine_order_hash would collide to a constant sha256(b\"\") "
            "hash if silently swallowed, which is unsafe. Fix the actor_planner "
            "import/derivation before relying on the Nautilus-native cache."
        ) from exc
    return hashlib.sha256(payload).hexdigest()[:16]


# Fields that are known, by inspection, to only affect Replay Nautilus
# fills/PnL/bookkeeping and NEVER the cached INDICATOR stream that Cribado
# snapshots (execution mode, exit mechanics, fees, slippage, sizing,
# leverage, run bookkeeping/output plumbing). This is now a BLACKLIST, not a
# whitelist: `_config_cache_relevant_source()` hashes every annotated
# BacktestConfig field EXCEPT these. A brand-new BacktestConfig field that
# nobody classifies here is therefore included in the hash BY DEFAULT
# (fail-closed — an unclassified field causes extra/needless invalidation,
# never a silently stale cache). This inverts the previous whitelist
# design, which was fail-OPEN to new fields: a future cache-relevant field
# added without a matching whitelist entry would never enter the hash and
# the Cribado cache would silently stay stale for that field's changes.
#
# IMPORTANT: this set is exactly the complement of the pre-inversion whitelist
# (the retired `_CACHE_RELEVANT_CONFIG_FIELDS` constant) among BacktestConfig's
# current fields, so today's hash is byte-identical to the pre-inversion
# whitelist hash (no needless invalidation of existing cache artifacts from
# this change alone).
_CACHE_EXECUTION_ONLY_CONFIG_FIELDS = frozenset(
    {
        "strategy_file",
        "strategy_name",
        "force_enabled",
        "date_from",
        "date_to",
        "execution_mode",
        "native_bracket_exits",
        "initial_capital",
        "maker_fee",
        "taker_fee",
        "entry_fee_type",
        "exit_fee_type",
        "slippage_pct",
        "max_position_size_pct",
        "allow_shorts",
        "sizing_mode_override",
        "fixed_usd_amount_override",
        "leverage",
        "max_leverage",
        "output_dir",
        "save_trades",
        "save_equity_curve",
        "verbose",
        "max_trades",
        # Funding settlement (2026-07-12-nautilus-funding-settlement, Q5):
        # execution-only — funding books at the strategy PnL layer, never in
        # the cached indicator stream. Must stay blacklisted so toggling it
        # never forces a needless Cribado rebuild.
        "funding_settlement_enabled",
    }
)


def _config_cache_relevant_source(config_path: Path) -> bytes:
    """Extract the cache-relevant BacktestConfig field definitions.

    ``config.py`` mixes fields that shape the cached INDICATOR stream (mode,
    symbol, timeframes, imbalance_warmup_*, ...) with pure execution/fill
    fields (execution_mode, native_bracket_exits, maker_fee, taker_fee,
    slippage_pct, leverage, sizing_mode_override, ...) that only affect Replay
    Nautilus fills/PnL and never touch what Cribado snapshots. Hashing the
    whole file byte-for-byte needlessly invalidates the Cribado cache
    whenever an execution-only default changes — e.g. ADR-0008's
    native_bracket_exits flip forced a full rebuild for a change that never
    touches cached indicator output.

    Field selection is BLACKLIST-based (``_CACHE_EXECUTION_ONLY_CONFIG_FIELDS``):
    every annotated BacktestConfig field is hashed EXCEPT the known
    execution-only ones. This is deliberately fail-CLOSED — a brand-new
    field that nobody classifies is hashed by default, so at worst it causes
    a needless extra rebuild, never a silently stale cache. (The prior
    whitelist design was fail-open: an unclassified new cache-relevant field
    would never enter the hash.)

    If parsing fails for any reason, fall back to hashing the whole file —
    erring toward extra invalidation, never toward a stale cache.
    """
    if not config_path.exists():
        return b""
    try:
        import ast

        source = config_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        lines = source.splitlines()
        snippets: list[str] = []
        found_fields: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                found_fields.add(node.target.id)
                if node.target.id in _CACHE_EXECUTION_ONLY_CONFIG_FIELDS:
                    continue
                start = node.lineno
                end = getattr(node, "end_lineno", node.lineno)
                snippets.append(f"{node.target.id}=" + "\n".join(lines[start - 1 : end]))
        if not found_fields:
            # AST walk found no annotated fields at all — something is
            # structurally wrong with config.py. Fall back to whole-file
            # hashing rather than silently producing an empty/blind hash.
            _log.warning(
                "cache: no annotated BacktestConfig fields found in %s — "
                "falling back to whole-file hashing",
                config_path,
            )
            return config_path.read_bytes()
        if not snippets:
            # JD-B-001: found_fields is non-empty but EVERY found field was in
            # the execution-only blacklist, so `snippets` collapsed to empty
            # and the old code hashed b"" — a whitelisted-out cache-relevant
            # field added later (or a bug that mis-blacklists an existing one)
            # could silently never invalidate the cache. Fail-CLOSED the same
            # way as the found_fields-empty branch above: hash the whole file
            # rather than an empty/blind hash.
            _log.warning(
                "cache: all %d annotated BacktestConfig field(s) found in %s are "
                "execution-only (blacklisted) — falling back to whole-file hashing "
                "instead of an empty cache-relevant hash",
                len(found_fields),
                config_path,
            )
            return config_path.read_bytes()
        return "\n".join(sorted(snippets)).encode("utf-8")
    except Exception:
        return config_path.read_bytes()


def _code_hash(indicator_dirs: list[Path]) -> str:
    """Compute a stable hash of indicator source code for cache invalidation."""
    hasher = hashlib.md5()
    for directory in indicator_dirs:
        if not directory.exists():
            continue
        for py_file in sorted(directory.rglob("*.py")):
            hasher.update(py_file.read_bytes().replace(b"\r\n", b"\n"))
    return hasher.hexdigest()[:16]


# WU7 (cribado-r2-sibling-paths, prereq 3b) — hashed-input constants extracted
# from the previously-inline lists inside _compute_hash_for_backend_nautilus,
# so B1 (test_full_actor_order_hash_coverage.py) and F2 (temp-copy hash test
# isolation) have a SINGLE source of truth instead of re-declaring the same
# paths. HASH-NEUTRAL: this is a pure extraction — the values are byte-for-byte
# identical to the previous inline lists, so _compute_hash_for_backend_nautilus()
# output is unchanged (verified by test_hash_is_deterministic_across_calls and
# the ADR-4 negative test immediately after this WU).
_HASHED_INDICATOR_DIRS: tuple[str, ...] = ("general", "orderflow", "technical")
"""Subdirectories of ``backend_nautilus/indicators/`` walked (``rglob('*.py')``)
by ``_compute_hash_for_backend_nautilus()``."""

_HASHED_SPECIFIC_FILES: tuple[str, ...] = (
    "backend_nautilus/backtest/bar_snapshot_actor.py",
    "backend_nautilus/backtest/engine_runner.py",
    "backend_nautilus/registry/adapter.py",
    "backend_nautilus/data/catalog_helpers.py",
    "backend_nautilus/backtest/actor_planner.py",
    "backend_nautilus/indicators/base_accumulator_actor.py",
    "backend_nautilus/data/klines.py",
    "backend_nautilus/data/klines_1d.py",
    "backend_nautilus/data/oi_lookup.py",
    "backend_nautilus/backtest/cache_build_core.py",
    "backend_nautilus/backtest/data_loader.py",
    "backend_nautilus/indicators/errors.py",
)
"""Repo-relative POSIX paths (relative to the project root) of individual
files hashed in addition to ``_HASHED_INDICATOR_DIRS`` — see the docstring of
``_compute_hash_for_backend_nautilus`` for why each one is here."""


def _compute_hash_for_backend_nautilus(project_root: "Path | None" = None) -> str:
    """Compute code hash from cache-relevant Nautilus indicator actors and backtest core.

    Includes specific backtest-core files in addition to the indicator
    directories so that changes to bar_snapshot_actor.py, engine_runner.py,
    registry/adapter.py, data/catalog_helpers.py, or actor_planner.py invalidate
    the cache automatically. catalog_helpers.py produces the TradeTick/Bar objects
    fed into the replay engine, and actor_planner.py selects which value-producing
    actors run — both directly shape the cached registry stream.

    Also includes base_accumulator_actor.py, data/klines.py, data/klines_1d.py,
    data/oi_lookup.py, and backtest/cache_build_core.py:
    base_accumulator_actor.py is the base class of 15 of 19 actors and sits at
    the top level of indicators/ (a sibling of the rglob'd general/orderflow/
    technical subdirs), so it is never reached by the directory walk above; it
    owns warmup resampling (_resample_klines) and bounded-klines loading
    (_load_klines_bounded). data/klines.py, data/klines_1d.py, and
    data/oi_lookup.py seed warmup state (OHLCV/OI aggregation) for VWAP,
    vwap_multiperiod, volume_profile, price_levels, bar_stats, and the OI
    tracker/signals. cache_build_core.py owns chunk_with_warmup() (the
    warmup-window math) and the canonical-plan guard. data_loader.py and
    config.py own optional Imbalance aggTrades warmup selection/config — all
    of these directly shape cached or warmup-seeded published values.

    config.py is NOT hashed wholesale: only the cache-relevant
    BacktestConfig fields (see _CACHE_EXECUTION_ONLY_CONFIG_FIELDS /
    _config_cache_relevant_source) participate. Pure execution/fill fields
    (execution_mode, native_bracket_exits, maker_fee, taker_fee,
    slippage_pct, leverage, sizing_mode_override, ...) shape Replay Nautilus
    fills/PnL, never the cached indicator stream, so changing them must not
    invalidate the Cribado cache (GPT judge follow-up — ADR-0008's
    native_bracket_exits flip was needlessly invalidating the cache before
    this fix).

    Deliberately excludes the entire backtest/ dir to avoid volatile churn from
    non-indicator files (ADR-4: add specific files, not whole dirs). simulator.py
    and metrics.py stay excluded — they act on post-evaluation fills/PnL, not on
    the registry/Tick/Bar stream that the cache snapshots.

    Also includes indicators/errors.py (WU2, cribado-cache-hardening) and the
    CACHE_SCHEMA_VERSION constant. errors.py sits at the top level of
    indicators/ — same blind-spot class as base_accumulator_actor.py — and
    defines the error/sentinel value shapes actors emit. CACHE_SCHEMA_VERSION
    is the human-controlled lever for schema-shaping changes INSIDE cache.py
    itself (snapshot_copy/isolate_containers, CacheStorage.save
    serialization, DayCache metadata assembly) that no hashed file covers —
    see its docstring above for the bump-discipline convention. nautilus_cache.py
    stays deliberately EXCLUDED (ADR-4 orchestration exclusion, negative test
    test_code_hash_coverage.py:112-133) — this WU adds a lever and one file,
    it does not widen the specific-file/wholesale-dir boundary.

    WU7 (cribado-r2-sibling-paths, prereq 3b): *project_root* is an optional
    override, defaulting to the real repo root (``Path(__file__).resolve()
    .parent.parent.parent``) — byte-identical behavior to before this param
    existed. Used by F2's hash-coverage test to hash a TEMPORARY COPY of the
    hashed inputs instead of mutating the real source tree in place. The set
    of directories/files walked is now the module-level
    ``_HASHED_INDICATOR_DIRS`` / ``_HASHED_SPECIFIC_FILES`` constants (single
    source of truth, also consumed by B1's actor-coverage test) instead of an
    inline list — a pure extraction, the hash output is unchanged.
    """
    if project_root is None:
        project_root = Path(__file__).resolve().parent.parent.parent
    hasher = hashlib.md5()

    # Hash indicator directories (original coverage)
    for subdir in _HASHED_INDICATOR_DIRS:
        directory = project_root / "backend_nautilus" / "indicators" / subdir
        if not directory.exists():
            continue
        for py_file in sorted(directory.rglob("*.py")):
            hasher.update(py_file.read_bytes().replace(b"\r\n", b"\n"))

    # Hash specific backtest-core files (WS-B.5 expansion + PR1/A catalog_helpers
    # + A1 actor_planner). actor_planner.py SELECTS which value-producing actors
    # run for a build, so it shapes the cached registry stream and belongs in the
    # key — same logic as bar_snapshot_actor.py. WU2 (cribado-cache-hardening):
    # indicators/errors.py sits at the top level of indicators/ (sibling of the
    # rglob'd general/orderflow/technical subdirs — never reached by the
    # directory walk above, same blind-spot class as base_accumulator_actor.py).
    # It defines the error/sentinel value SHAPES actors emit; a change there can
    # reshape published values without touching any hashed indicator file.
    for relative_path in _HASHED_SPECIFIC_FILES:
        specific_file = project_root / relative_path
        if specific_file.exists():
            hasher.update(specific_file.read_bytes().replace(b"\r\n", b"\n"))

    # config.py: only the cache-relevant field defs, not the whole file (see
    # _config_cache_relevant_source docstring above _code_hash).
    config_path = project_root / "backend_nautilus" / "backtest" / "config.py"
    hasher.update(_config_cache_relevant_source(config_path).replace(b"\r\n", b"\n"))

    # WU2 (cribado-cache-hardening): fold the human-controlled
    # CACHE_SCHEMA_VERSION lever into the hash (see its docstring above) —
    # this is the sanctioned way to invalidate the cache for a
    # snapshot-serialization/metadata-schema change in cache.py itself,
    # which is NOT hashed wholesale (ADR-4 specific-file discipline; hashing
    # cache.py churnily would defeat the purpose of the specific-file list).
    hasher.update(str(CACHE_SCHEMA_VERSION).encode("utf-8"))

    # Native selection is a separate cache identity until exact parity is proven.
    # Hash the host, loader, locking helper and the exact verified artifact.
    from backend_nautilus.backtest.actor_planner import native_engine_selection
    native_selection = native_engine_selection()
    if native_selection:
        from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256
        from backend_nautilus.native.engine_native import SOURCE_SHA256, load_native
        from backend_nautilus.native.engine_provenance import source_sha256
        load_native(NATIVE_ENGINE_SHA256)
        actual_source = source_sha256(project_root / "backend_nautilus/native/engine")
        if actual_source != SOURCE_SHA256:
            raise CacheContractError("native indicator engine source digest mismatch; rebuild and repin")
        hasher.update(("native_engine_source_sha256=" + actual_source + "\0").encode("utf-8"))
        hasher.update(("RTB_NATIVE_ENGINE=" + ",".join(sorted(native_selection)) + "\0").encode("utf-8"))
        for relative in (
            "backend_nautilus/indicators/native_engine_actor.py",
            "backend_nautilus/native/engine_native.py",
            "backend_nautilus/native/footprint_native.py",
            f"backend_nautilus/native/artifacts/{NATIVE_ENGINE_SHA256[:16]}/rtb_indicator_engine.pyd",
        ):
            path = project_root / relative
            content = path.read_bytes()
            if relative.endswith(".pyd"):
                if hashlib.sha256(content).hexdigest() != NATIVE_ENGINE_SHA256:
                    raise CacheContractError("native indicator engine artifact digest mismatch")
            else:
                content = content.replace(b"\r\n", b"\n")
            hasher.update(content)

    # The engine affects actor output even when our own sources are unchanged.
    # Missing or malformed version must fail closed, never collide with old caches.
    import nautilus_trader

    version = nautilus_trader.__version__
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError("Cannot determine NautilusTrader version for cache identity")
    hasher.update(b"\x00nautilus_trader_version\x00")
    hasher.update(version.encode("utf-8"))

    return hasher.hexdigest()[:16]


def actor_plan_hash(actor_plan: dict[str, Any] | None = None) -> str:
    """Return deterministic short hash for actor-plan metadata."""
    payload = actor_plan if actor_plan is not None else default_actor_plan_metadata()
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def default_actor_plan_hash() -> str:
    """Hash for the Slice A full canonical Nautilus cache actor plan."""
    return actor_plan_hash(default_actor_plan_metadata())


def resolve_nautilus_cache_context(
    *,
    symbol: str = "btcusdt",
    execution_mode: str = "compat_fixed_slippage",
    actor_plan: dict[str, Any] | None = None,
    code_hash: str | None = None,
) -> CacheContext:
    """Resolve deterministic cache key context for builder/evaluator defaults.

    Both the cache builder (build_cache_nautilus.py) and the evaluator
    (nautilus_cache_evaluator.py) must call this function to construct their
    CacheContext.  Computing ``engine_order_hash`` here — from the shared
    ``FULL_ACTOR_ORDER`` constant in actor_planner — guarantees that builder and
    evaluator always agree on the value (design risk #1 mitigation).
    """
    metadata = actor_plan if actor_plan is not None else default_actor_plan_metadata()
    return CacheContext(
        symbol=symbol.upper(),
        code_hash=code_hash or _compute_hash_for_backend_nautilus(),
        actor_plan_hash=actor_plan_hash(metadata),
        execution_mode=execution_mode,
        engine_order_hash=_engine_order_hash(),
        actor_plan=dict(metadata),
    )


@dataclass(frozen=True)
class CacheKey:
    """Unique cache key for one UTC day and execution context.

    The 6th segment ``engine_order_hash`` (added in C3, 2026-06-15) captures the
    actor registration order at build time.  Files built before C3 have a 5-segment
    filename and are treated as MISS under the new key — they will never silently
    match.  Operator action: delete the stale 5-segment cache and rebuild.

    ``engine_order_hash`` defaults via ``_engine_order_hash()`` so existing call
    sites that omit the field automatically receive the current canonical hash.
    This keeps all pre-C3 test helpers and builder/evaluator code correct without
    requiring every call site to be updated.
    """

    date: str
    symbol: str
    code_hash: str
    actor_plan_hash: str
    execution_mode: str
    engine_order_hash: str = field(default_factory=_engine_order_hash)

    @classmethod
    def from_context(cls, context: "CacheContext", *, date: str) -> "CacheKey":
        """Build a ``CacheKey`` for *date* from a resolved ``CacheContext``.

        Strictly additive (PR4, D2): unifies key construction so the facade
        (``nautilus_cache.py``) and the CLI (``scripts/build_cache_nautilus.py``)
        builders cannot drift in how they assemble a ``CacheKey``. The
        ``engine_order_hash`` is always taken EXPLICITLY from *context* —
        never re-derived via the dataclass ``default_factory`` — so both
        builders always agree with whatever hash the context was resolved
        with at ``resolve_nautilus_cache_context()`` time.
        """
        return cls(
            date=date,
            symbol=context.symbol,
            code_hash=context.code_hash,
            actor_plan_hash=context.actor_plan_hash,
            execution_mode=context.execution_mode,
            engine_order_hash=context.engine_order_hash,
        )

    def file_name(self) -> str:
        safe_symbol = self.symbol.upper()
        safe_mode = self.execution_mode.replace("/", "_")
        # 6th segment: engine_order_hash captures FULL_ACTOR_ORDER; any reorder →
        # different hash → different filename → old cache files are auto-invalidated.
        return (
            f"{self.date}__{safe_symbol}__{self.code_hash}"
            f"__{self.actor_plan_hash}__{safe_mode}__{self.engine_order_hash}.pkl.gz"
        )


@dataclass
class RegistrySnapshot:
    """Point-in-time snapshot of indicator values at a strategy boundary."""

    timestamp_ms: int
    values: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class DayCache:
    """Cached indicator stream for a single trading day."""

    key: CacheKey
    snapshots: list[RegistrySnapshot]
    total_ticks: int = 0
    timeframes: list[str] = field(default_factory=lambda: ["5m", "15m", "1h", "4h", "1D"])
    metadata: dict[str, Any] = field(default_factory=dict)


def _snapshot_values_for_aliveness(snap: "RegistrySnapshot | dict[str, Any]") -> dict[str, Any] | None:
    """Extract the ``values`` payload from either a ``RegistrySnapshot`` or a
    raw dict-shaped snapshot (e.g. the ``{"values": ...}`` shape read back
    from a stored artifact before ``_build_day_cache`` reconstructs it)."""
    if isinstance(snap, RegistrySnapshot):
        return snap.values
    if isinstance(snap, dict):
        return snap.get("values")
    return None


def is_dead_day(snapshots: "list[RegistrySnapshot] | list[dict[str, Any]]") -> bool:
    """WU5 (cribado-cache-hardening, CR-7) — semantic non-emptiness predicate.

    A day is DEAD (fail-loud) iff it has ONE OR MORE snapshots (bars DID
    close that day) but EVERY snapshot's ``values`` is empty (``{}``/``None``)
    or every individual value inside every snapshot's ``values`` dict is
    ``None``.

    A day with ZERO snapshots is LEGITIMATELY empty (no 5m bar closes — e.g.
    a genuine data-gap day) and is NOT dead; this exactly matches
    ``_validate_snapshot_payload_structure``'s existing contract that an
    empty snapshot list is valid (``cache.py`` docstring, "An EMPTY list is
    valid"). The discriminator is snapshot COUNT, not value-presence alone —
    do NOT collapse this to a bare ``not any(...)`` over an empty list
    (that would incorrectly flag a legit zero-snapshot day as dead).

    Deliberately count-based (not canonical-key presence) per design.md
    Decision 3 — coupling to the actor catalog would be brittle across
    ADR-0012's legitimate high-TF key masking.
    """
    if len(snapshots) == 0:
        return False
    for snap in snapshots:
        values = _snapshot_values_for_aliveness(snap)
        if not values:
            continue
        if any(v is not None for v in values.values()):
            return False
    return True


def day_cached_with_matching_warmup(
    storage: "CacheStorage",
    key: "CacheKey",
    *,
    expected_warmup_days: int,
    expected_chunk_start_day: str,
) -> bool:
    """WU11 (cribado-r2-sibling-paths, A2) — predicado compartido de skip-guard.

    Devuelve ``True`` únicamente cuando el artefacto de *key* existe, es
    legible (no corrupto), su metadata de PROVENANCE de build almacenada
    (``warmup_days``/``chunk_start_day``) coincide con los valores del chunk
    ACTUALMENTE solicitado, Y no es un día muerto (velas cerraron pero cada
    valor publicado es vacío/``None`` — ver ``is_dead_day``).

    Este es el HOME CANÓNICO ÚNICO del predicado (design.md Decisión 1, A2):
    antes vivía solo en ``scripts/build_cache_nautilus.py`` como
    ``_day_cached_with_matching_warmup`` y el CLI, el facade
    (``nautilus_cache.py``) y (indirectamente) el marker del range-driver
    podían divergir sobre "¿este día cacheado sigue siendo válido?". Mover el
    cuerpo acá (``cache.py``, NO hasheado — ver ``_HASHED_INDICATOR_DIRS`` /
    ``_HASHED_SPECIFIC_FILES``) da un único punto de verdad sin imports
    circulares (``cache.py`` ya define ``is_dead_day``/``CacheStorage``/
    ``CacheKey``). El CLI mantiene un re-export delgado bajo el mismo nombre
    de módulo para no romper los imports de los tests de RONDA-1.

    Warmup es una propiedad de PROVENANCE de build, no parte de la identidad
    de archivo de ``CacheKey`` (``code_hash``/``actor_plan_hash``/
    ``execution_mode``/``engine_order_hash`` únicamente). Dos builds del mismo
    día/code_hash/actor_plan_hash pero con ``--warmup-days`` DISTINTO no deben
    tratarse como intercambiables por el skip-guard (spec cache-key-integrity,
    "Warmup Days Are Part of Cache Artifact Identity").

    Un artefacto legacy que antecede esta metadata (sin las keys
    ``warmup_days``/``chunk_start_day``) también falla la comparación —
    fail-closed: reconstruir en vez de confiar silenciosamente en un
    artefacto sin etiquetar.

    Plegar ``NOT is_dead_day(...)`` acá también significa que un artefacto
    muerto-pero-legible (WU5 aliveness gate) nunca es tratado como cobertura
    válida por NINGÚN skip-guard: se reconstruye, lo que o bien lo sana
    (falla transitoria) o vuelve a fallar ruidoso vía el build-time gate
    (muerto persistente) — de cualquier forma el build converge en vez de
    saltarse el día muerto para siempre.

    Función pura, sin import del engine de Nautilus — deliberadamente
    llamable ANTES de cualquier import pesado del engine, así la decisión de
    skip-guard entera se mantiene testeable en sys-py. Decodifica el archivo una
    sola vez y reutiliza el payload para metadata y snapshots, sin engine.
    """
    if not storage.exists(key):
        return False
    path = storage._read_path_for(key)
    try:
        data = storage._read_raw(path)
        storage._validate_raw_readability(data)
        stored_key = storage._raw_key(data, key)
    except AttributeError:
        raise
    except Exception:
        return False
    if storage._artifact_stale_fields(key, stored_key, path):
        return False
    metadata = dict(data.get("metadata") or {})
    if metadata.get("warmup_days") != expected_warmup_days:
        return False
    if metadata.get("chunk_start_day") != expected_chunk_start_day:
        return False
    try:
        storage._validate_snapshot_payload_structure(data)
        day_cache = storage._build_day_cache(data, stored_key)
    except AttributeError:
        raise
    except Exception as exc:
        _log.warning(
            "Corrupt nautilus_native cache payload ignored on load: "
            "path=%s date=%s exception=%s", path, key.date, exc,
        )
        return False
    if is_dead_day(day_cache.snapshots):
        return False
    return True


def isolate_containers(value: Any) -> Any:
    """Copia recursiva de aislamiento para contenedores mutables del registry.

    Reconstruye recursivamente dict/list/set/tuple para que ningún contenedor
    mutable (ni un mutable envuelto dentro de un tuple) sea compartido entre
    snapshots o entre contextos de estrategia en modo batch.  Los scalars
    inmutables (int, float, str, bool, None) se devuelven por referencia —
    no pueden mutarse in-place, así que compartirlos es seguro y barato.

    PRECONDICIÓN: los valores del snapshot son acíclicos (con forma de JSON).
    Se usa recursión directa sin detección de ciclos (memo); no agregar manejo
    de ciclos aquí — los valores del registry nunca son auto-referenciales.
    """
    if isinstance(value, dict):
        return {k: isolate_containers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [isolate_containers(v) for v in value]
    if isinstance(value, (set, frozenset)):
        # G2 (cribado-r2-sibling-paths): un set/frozenset en un valor de
        # snapshot del registry es una VIOLACIÓN DE CONTRATO — la
        # PRECONDICIÓN de esta función es que los valores tienen forma de
        # JSON (ver docstring), y JSON no tiene sets. Antes esto se
        # normalizaba silenciosamente reconstruyendo un set nuevo (mismo
        # orden de iteración no determinístico entre runs — bytes NO
        # reproducibles). Falla ruidoso en vez de esconder un bug de
        # determinismo upstream: si este path se dispara, hay un actor
        # publicando algo que nunca debió llegar acá.
        raise CacheContractError(
            f"isolate_containers: set/frozenset en un valor de snapshot del "
            f"registry ({value!r}) — orden de bytes no determinístico, "
            "prohibido. Los valores del registry deben tener forma de JSON "
            "(dict/list/tuple/scalar)."
        )
    if isinstance(value, tuple):
        return tuple(isolate_containers(v) for v in value)
    # Scalar inmutable (int, float, str, bool, None) — seguro compartir.
    return value


def snapshot_copy(store: dict[str, Any]) -> dict[str, Any]:
    """Copia defensiva recursiva del store del registry (write path).

    Reconstruye el dict de top-level y aplica ``isolate_containers`` a cada
    valor para aislar recursivamente los contenedores mutables anidados
    (ej. ``bar_stats_4h_history`` es una lista de dicts; el one-level copy
    anterior dejaba los dicts internos compartidos entre snapshots, lo que
    permitía que una mutación tardía del actor corrompiera snapshots previos).

    ``CacheWriter`` acumula todos los snapshots del día en memoria antes del
    único ``save()``, por lo que sin este aislamiento una mutación tardía
    sangraría hacia snapshots anteriores.  Los scalars inmutables se comparten
    por referencia para evitar copias innecesarias.
    """
    return {key: isolate_containers(value) for key, value in store.items()}


class CacheWriter:
    """Captures registry snapshots during a live backtest replay."""

    def __init__(self, registry: Any):
        self._registry = registry
        self._snapshots: list[RegistrySnapshot] = []

    def snapshot(self, timestamp_ms: int) -> None:
        """Capture all indicator values from the registry at this timestamp.

        Uses a container-recursive defensive copy (``snapshot_copy`` →
        ``isolate_containers``) so mutable container values, including NESTED
        ones (e.g. ``bar_stats_{tf}_history`` = list[dict], or ``cvd_history_{tf}``
        lists mutated in-place by actors), are not shared across the day's
        accumulated snapshots — a later in-place mutation must not retroactively
        corrupt an earlier captured snapshot.
        """
        values: dict[str, Any] = {}
        if hasattr(self._registry, "_values"):
            values = snapshot_copy(self._registry._values)
        elif hasattr(self._registry, "_store"):
            values = snapshot_copy(self._registry._store)
        elif hasattr(self._registry, "get_all"):
            values = snapshot_copy(self._registry.get_all())

        self._snapshots.append(RegistrySnapshot(
            timestamp_ms=timestamp_ms,
            values=values,
            metadata={"snapshot_time_ms": timestamp_ms, "boundary": "5m_bar_close"},
        ))

    @property
    def snapshots(self) -> list[RegistrySnapshot]:
        return self._snapshots

    def clear(self) -> None:
        self._snapshots.clear()


class CacheStorage:
    """File-based storage for canonical Nautilus-native cache artifacts."""

    def __init__(self, cache_dir: Path = CACHE_DIR_DEFAULT):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: CacheKey) -> Path:
        return self.cache_dir / key.file_name()

    def _read_path_for(self, key: CacheKey) -> Path:
        """Prefer the canonical artifact; fall back only to the pinned alias."""
        canonical = self._path_for(key)
        if canonical.exists():
            return canonical
        for code_hash in sorted(accepted_code_hashes(key.code_hash) - {key.code_hash}):
            path = self._path_for(replace(key, code_hash=code_hash))
            if path.exists():
                return path
        return canonical

    def exists(self, key: CacheKey) -> bool:
        """Return True for canonical or explicitly compatible artifacts."""
        return self._read_path_for(key).exists()

    def save(self, day_cache: DayCache) -> None:
        """Save a day's cache to the strict canonical schema.

        Writes are atomic: the payload is first written to a temporary file in
        the SAME directory as the final path, flushed and fsynced, then moved
        into place with ``os.replace()``. ``os.replace()`` is atomic on POSIX
        and, on Windows, replaces an existing destination in a single
        filesystem call — so a crash or kill mid-write can never leave a
        partially-written file at the final path. Without this, ``exists()``
        would report a truncated/corrupt file as a valid cache hit, and the
        evaluator would only discover the corruption deep inside ``load()``
        instead of triggering a clean rebuild.
        """
        key = day_cache.key
        metadata = dict(day_cache.metadata)
        metadata.setdefault("cache_schema_version", CACHE_SCHEMA_VERSION)
        metadata.setdefault("source", CACHE_SOURCE_NAUTILUS_NATIVE)
        metadata.setdefault("snapshot_boundary", "5m_bar_close")
        metadata.setdefault("actor_plan", default_actor_plan_metadata())
        data = {
            "schema_version": CACHE_SCHEMA_VERSION,
            "source": CACHE_SOURCE_NAUTILUS_NATIVE,
            "key": {
                "date": day_cache.key.date,
                "symbol": day_cache.key.symbol.upper(),
                "code_hash": key.code_hash,
                "actor_plan_hash": day_cache.key.actor_plan_hash,
                "execution_mode": day_cache.key.execution_mode,
                "engine_order_hash": day_cache.key.engine_order_hash,
            },
            "metadata": metadata,
            "snapshots": [(s.timestamp_ms, s.values, s.metadata) for s in day_cache.snapshots],
            "total_ticks": day_cache.total_ticks,
            "timeframes": day_cache.timeframes,
        }
        path = self._path_for(key)
        self._atomic_write(path, data)

    def _atomic_write(self, path: Path, data: dict[str, Any]) -> None:
        """Pickle+gzip *data* into *path* via a tmp-file + os.replace() swap.

        ``mtime=0`` pins the gzip header's MTIME field to a constant instead of
        the current wall-clock (the ``gzip`` module's default). Without this,
        two builds of the SAME range/day produce byte-DIFFERENT ``.pkl.gz``
        files purely because they ran at different wall-clock times — breaking
        determinism verification (diffing/hashing two builds of the same
        range) even though the pickled payload is identical. This has zero
        effect on the decompressed content (R1-004).
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(tmp_fd, "wb") as raw_f:
                with gzip.GzipFile(fileobj=raw_f, mode="wb", mtime=0) as gz_f:
                    pickle.dump(data, gz_f, protocol=pickle.HIGHEST_PROTOCOL)
                raw_f.flush()
                os.fsync(raw_f.fileno())
            os.replace(tmp_name, str(path))
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def save_empty(self, key: CacheKey) -> None:
        self.save(DayCache(key=key, snapshots=[], total_ticks=0))

    def _candidate_paths_for_date(self, key: CacheKey) -> list[Path]:
        date_prefix = f"{key.date}__{key.symbol.upper()}__"
        return sorted(self.cache_dir.glob(f"{date_prefix}*.pkl.gz"))

    def _read_raw(self, path: Path) -> dict[str, Any]:
        with gzip.open(str(path), "rb") as f:
            return pickle.load(f)

    def _is_corrupt(self, path: Path) -> bool:
        """Return True when *path* cannot be read back as a valid cache artifact.

        Shared readability primitive used by both ``check_integrity()`` (R1 —
        surfaces corrupt files instead of silently dropping them) and the build
        skip-guard in ``scripts/build_cache_nautilus.py`` (R3 — a corrupt-but-
        present file must never be mistaken for "already cached"). This is a
        presence-of-readable-payload check ONLY — it does NOT impose any
        warmup_days or schema-version minimum, preserving the existing
        no-hard-reject contract on read.
        """
        try:
            data = self._read_raw(path)
            self._validate_raw_readability(data)
        except Exception:
            return True
        return False

    def _validate_raw_readability(self, data: dict[str, Any]) -> None:
        fallback = CacheKey("", "BTCUSDT", "", "", "compat_fixed_slippage", engine_order_hash="")
        self._raw_key(data, fallback)
        self._validate_snapshot_payload_structure(data)

    def _validate_snapshot_payload_structure(self, data: dict[str, Any]) -> None:
        """Validate the shape of ``data['snapshots']`` without imposing minimums.

        Contract (WU3/F3): ``snapshots`` must be a list whose every entry is a
        3-element ``(timestamp, values, metadata)`` tuple — matching exactly
        what ``save()`` writes (``(s.timestamp_ms, s.values, s.metadata)``).
        ``timestamp`` must be numeric; ``values``/``metadata`` must be dicts or
        ``None``. An EMPTY list is valid (days with no 5m bar closes). This is a
        STRUCTURE check only — it imposes NO count/warmup/schema minimum, so it
        never hard-rejects an otherwise-valid (incl. legacy) payload.

        Raises ``CacheInvalidSnapshotError`` on the first malformed entry.
        """
        snaps = data.get("snapshots", [])
        if not isinstance(snaps, list):
            raise CacheInvalidSnapshotError(
                f"snapshots payload is not a list: type={type(snaps).__name__}"
            )
        for idx, entry in enumerate(snaps):
            if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                raise CacheInvalidSnapshotError(
                    f"snapshots[{idx}] is not a 3-element (ts, values, metadata) tuple: {entry!r}"
                )
            ts, vals, meta = entry
            if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                raise CacheInvalidSnapshotError(
                    f"snapshots[{idx}] timestamp is not numeric: {ts!r}"
                )
            # A non-finite timestamp (inf/nan) passes the numeric isinstance
            # check but explodes in _build_day_cache's int(ts) (OverflowError /
            # ValueError). Reject it here so load_strict() surfaces the named
            # contract error instead of a raw arithmetic exception.
            if isinstance(ts, float) and not math.isfinite(ts):
                raise CacheInvalidSnapshotError(
                    f"snapshots[{idx}] timestamp is not finite: {ts!r}"
                )
            if vals is not None and not isinstance(vals, dict):
                raise CacheInvalidSnapshotError(
                    f"snapshots[{idx}] values is not a dict: type={type(vals).__name__}"
                )
            if meta is not None and not isinstance(meta, dict):
                raise CacheInvalidSnapshotError(
                    f"snapshots[{idx}] metadata is not a dict: type={type(meta).__name__}"
                )

    def _raw_key(self, data: dict[str, Any], fallback: CacheKey) -> CacheKey:
        raw = data.get("key") or {
            "date": data.get("date", fallback.date),
            "symbol": data.get("symbol", fallback.symbol),
            "code_hash": data.get("code_hash", ""),
            "actor_plan_hash": data.get("actor_plan_hash", ""),
            "execution_mode": data.get("execution_mode", fallback.execution_mode),
        }
        # Pre-C3 files don't store engine_order_hash; default to "" so they never
        # accidentally match a current key (which carries the real hash).
        raw.setdefault("engine_order_hash", "")
        return CacheKey(**raw)

    def _stale_fields(self, requested: CacheKey, found: CacheKey) -> list[str]:
        checks = {
            "date": (requested.date, found.date),
            "symbol": (requested.symbol.upper(), found.symbol.upper()),
            "code_hash": (requested.code_hash, found.code_hash),
            "actor_plan_hash": (requested.actor_plan_hash, found.actor_plan_hash),
            "execution_mode": (requested.execution_mode, found.execution_mode),
            "engine_order_hash": (requested.engine_order_hash, found.engine_order_hash),
        }
        return [name for name, (expected, actual) in checks.items()
                if (not is_accepted_code_hash(expected, actual) if name == "code_hash" else expected != actual)]

    def _artifact_stale_fields(self, requested: CacheKey, found: CacheKey, path: Path) -> list[str]:
        stale = self._stale_fields(requested, found)
        if "code_hash" in stale:
            return stale
        if not isinstance(found.code_hash, str) or found.code_hash != path.name.split("__")[2]:
            stale.append("code_hash")
        return stale

    def _stale_message(self, requested: CacheKey, found: CacheKey, fields: list[str]) -> str:
        return (
            "Stale cache artifact rejected for nautilus_native: "
            f"date={requested.date} cache_dir={self.cache_dir} stale_fields={fields} "
            f"expected={{symbol:{requested.symbol.upper()}, code_hash:{requested.code_hash}, "
            f"actor_plan_hash:{requested.actor_plan_hash}, execution_mode:{requested.execution_mode}, "
            f"engine_order_hash:{requested.engine_order_hash}}} "
            f"found={{date:{found.date}, symbol:{found.symbol.upper()}, code_hash:{found.code_hash}, "
            f"actor_plan_hash:{found.actor_plan_hash}, execution_mode:{found.execution_mode}, "
            f"engine_order_hash:{found.engine_order_hash}}}"
        )

    def _warn_stale(self, requested: CacheKey, found: CacheKey) -> None:
        _log.warning("%s", self._stale_message(requested, found, self._stale_fields(requested, found)))

    def _build_day_cache(self, data: dict[str, Any], stored_key: CacheKey) -> DayCache:
        snapshots = [
            RegistrySnapshot(int(ts), dict(vals or {}), dict(meta or {}))
            for ts, vals, meta in data.get("snapshots", [])
        ]
        return DayCache(
            key=stored_key,
            snapshots=snapshots,
            total_ticks=int(data.get("total_ticks", 0) or 0),
            timeframes=data.get("timeframes", ["5m", "15m", "1h", "4h", "1D"]),
            metadata=dict(data.get("metadata") or {}),
        )

    def load_metadata_only(self, key: CacheKey) -> dict[str, Any] | None:
        """Read only the stored ``metadata`` dict for *key*, without unpacking snapshots.

        WU3 (cribado-cache-hardening): a cheap, read-only alternative to
        ``load()``/``load_strict()`` for skip-guards that only need to
        compare build-provenance metadata (e.g. ``warmup_days``/
        ``chunk_start_day``) before deciding whether an existing artifact is
        safe to treat as "already cached" — see the chunk-level warmup
        skip-guard in ``scripts/build_cache_nautilus.py``. Deliberately
        read-only: it does not reconstruct ``RegistrySnapshot`` objects and
        therefore does not touch ``CACHE_SCHEMA_VERSION`` or any write path.

        Returns ``None`` for missing/stale/corrupt artifacts — same
        no-hard-reject contract as ``load()``.
        """
        path = self._read_path_for(key)
        if not path.exists():
            return None
        try:
            data = self._read_raw(path)
            stored_key = self._raw_key(data, key)
        except Exception:
            return None
        if self._artifact_stale_fields(key, stored_key, path):
            return None
        return dict(data.get("metadata") or {})

    def load(self, key: CacheKey) -> DayCache | None:
        """Load a canonical artifact, returning None for missing/stale/corrupt cache.

        A corrupt (unreadable/unpicklable) artifact is treated exactly like a
        missing or stale one — it must never crash the caller (F2). This is a
        readability check ONLY; it does not impose any warmup_days or schema
        minimum, preserving the existing no-hard-reject contract on read.
        """
        path = self._read_path_for(key)
        if not path.exists():
            candidates = self._candidate_paths_for_date(key)
            if candidates:
                try:
                    found = self._raw_key(self._read_raw(candidates[0]), key)
                except Exception as exc:
                    _log.warning(
                        "Corrupt nautilus_native cache candidate ignored on load: "
                        "path=%s date=%s exception=%s",
                        candidates[0],
                        key.date,
                        exc,
                    )
                    return None
                self._warn_stale(key, found)
            return None

        try:
            data = self._read_raw(path)
            stored_key = self._raw_key(data, key)
        except Exception as exc:
            _log.warning(
                "Corrupt nautilus_native cache artifact ignored on load: "
                "path=%s date=%s exception=%s",
                path,
                key.date,
                exc,
            )
            return None

        stale = self._artifact_stale_fields(key, stored_key, path)
        if stale:
            self._warn_stale(key, stored_key)
            return None
        # WU3 (F3): a structurally-corrupt-but-readable snapshots payload must
        # be treated as a miss, not crash the caller inside _build_day_cache.
        # Validate structure first so load() stays consistent with _is_corrupt
        # and load_strict() (e.g. a bool/non-finite timestamp that int() would
        # silently coerce or blow up is rejected uniformly as a miss).
        try:
            self._validate_snapshot_payload_structure(data)
            return self._build_day_cache(data, stored_key)
        except Exception as exc:
            _log.warning(
                "Corrupt nautilus_native cache payload ignored on load: "
                "path=%s date=%s exception=%s",
                path,
                key.date,
                exc,
            )
            return None

    def load_strict(self, key: CacheKey) -> DayCache:
        """Load and validate one day, raising named cache-contract errors."""
        path = self._read_path_for(key)
        if not path.exists():
            candidates = self._candidate_paths_for_date(key)
            if candidates:
                found = self._raw_key(self._read_raw(candidates[0]), key)
                raise CacheStaleError(self._stale_message(key, found, self._stale_fields(key, found)))
            raise CacheMissError(
                "Missing nautilus_native cache artifact: "
                f"cache_dir={self.cache_dir} requested_date={key.date} "
                f"symbol={key.symbol.upper()} execution_mode={key.execution_mode}"
            )

        data = self._read_raw(path)
        stored_key = self._raw_key(data, key)
        stale = self._stale_fields(key, stored_key)
        if stored_key.code_hash != path.name.split("__")[2] and "code_hash" not in stale:
            stale.append("code_hash")
        if stale:
            raise CacheStaleError(self._stale_message(key, stored_key, stale))
        if data.get("schema_version") != CACHE_SCHEMA_VERSION:
            raise CacheStaleError(
                f"Stale nautilus_native cache schema for {key.date}: "
                f"cache_dir={self.cache_dir} expected_schema={CACHE_SCHEMA_VERSION} "
                f"found_schema={data.get('schema_version')} stale_fields=['schema_version']"
            )
        if data.get("source") != CACHE_SOURCE_NAUTILUS_NATIVE:
            raise CacheStaleError(
                f"Stale cache source for {key.date}: cache_dir={self.cache_dir} "
                f"expected_source={CACHE_SOURCE_NAUTILUS_NATIVE} found_source={data.get('source')} "
                "stale_fields=['source']"
            )

        # WU3 (F3): validate payload STRUCTURE before building so a malformed
        # snapshots payload raises the named CacheInvalidSnapshotError contract
        # error instead of a raw unpacking ValueError deep inside _build_day_cache.
        self._validate_snapshot_payload_structure(data)
        day = self._build_day_cache(data, stored_key)
        self._validate_snapshots(day)
        # WU5 (CR-7): semantic non-emptiness / aliveness gate — a day with
        # bars but every published value empty/None must never be silently
        # trusted as valid cache coverage. Deliberately NOT folded into
        # _is_corrupt() (readability-only, no minimums — cache.py:678-682
        # docstring) or _validate_snapshots() (structural, not semantic) —
        # this is its own named contract error.
        if is_dead_day(day.snapshots):
            raise CacheDeadDayError(
                "Dead nautilus_native cache day rejected: "
                f"date={day.key.date} cache_dir={self.cache_dir} "
                f"snapshot_count={len(day.snapshots)} — bars closed but every "
                "published value is empty/None (total actor failure or wiring "
                "bug, not a legitimate data gap)."
            )
        return day

    def _validate_snapshots(self, day: DayCache) -> None:
        if day.total_ticks > 0 and len(day.snapshots) <= 1:
            raise CacheInvalidSnapshotError(
                "Invalid nautilus_native cache boundary snapshots: "
                f"date={day.key.date} cache_dir={self.cache_dir} snapshot_count={len(day.snapshots)} "
                "expected='more than one 5m_bar_close snapshot for a normal trading day'"
            )
        timestamps = [snap.timestamp_ms for snap in day.snapshots]
        if timestamps != sorted(timestamps):
            raise CacheInvalidSnapshotError(
                "Invalid nautilus_native cache snapshot order: "
                f"date={day.key.date} cache_dir={self.cache_dir}"
            )

    def load_range_strict(self, keys: list[CacheKey]) -> Iterator[DayCache]:
        """Preflight full requested coverage, then stream validated days.

        Materializing the whole range at once peaked at ~3.4 GB for a 176-day
        cache, which turned a long screening range into a ``MemoryError`` — and
        made it non-deterministic under memory pressure (e.g. with the supervisor
        running alongside). Both evaluator call sites consume the days in a
        single sequential pass, so nothing needs the full list. Peak retention
        drops from O(range) to O(1): in steady state roughly TWO days are live at
        once, since the consumer's loop variable still holds day N while
        ``load_strict`` decodes day N+1. Measured on synthetic days by
        ``scripts/measure_cache_range_memory.py``.

        **Days are always yielded in chronological order**, regardless of the
        order of *keys*. Cross-day strategy state (open position, daily counters,
        equity curve, 4h boundary) makes any other order silently wrong, and the
        eager-list version used to be re-sorted by its consumers. Sorting here
        keeps that guarantee in the library instead of relying on every future
        caller to remember it.

        The coverage preflight runs EAGERLY (at call time, not on first
        ``next()``). It covers everything decidable from the raw stored payload:
        presence, key staleness, ``schema_version``, ``source``, and
        snapshot-payload structure.

        **Honest limitation:** two per-day gates — ``_validate_snapshots``
        (snapshot count/order) and ``is_dead_day`` (semantic aliveness) — need
        the rebuilt ``DayCache`` and therefore still fire mid-iteration. A day
        that trips one of them at position 170/176 aborts the run only after 169
        days were evaluated. This is fail-CLOSED (the exception propagates out of
        the same public call, no result is ever returned) but no longer
        fail-FAST. Hoisting them would decode every day twice on the screening
        hot path; that trade was made deliberately, and is pinned by
        ``test_cache_range_streaming.py``.

        Callers that genuinely need every day resident at once must wrap this in
        ``list(...)`` explicitly and accept that cost.
        """
        ordered = sorted(keys, key=lambda key: key.date)
        self._preflight_range(ordered)
        return self._iter_validated(ordered)

    def _preflight_range(self, keys: list[CacheKey]) -> None:
        """Validate coverage for every requested key before loading any day.

        Covers every gate that can be decided from the RAW stored payload, which
        ``_read_raw`` already materializes here anyway: presence, key staleness,
        ``schema_version``, ``source``, and snapshot-payload structure. Keeping
        these eager matters because streaming moved day loading INTO the
        evaluation loop — without this, a bad day at position 170/176 would only
        be caught after 169 days had already been evaluated.

        Two gates deliberately stay deferred to ``load_strict``: ``_validate_snapshots``
        (snapshot count/order) and ``is_dead_day`` (semantic aliveness). Both need
        the fully rebuilt ``DayCache``, so hoisting them here would decode every
        day TWICE on the screening hot path. See ``load_range_strict`` for the
        honest statement of what that costs.
        """
        missing: list[str] = []
        stale: list[str] = []

        for key in keys:
            exact_path = self._read_path_for(key)
            if exact_path.exists():
                # File with the exact name exists — still check for staleness
                # (key fields embedded in the name match, but schema/source may not).
                # Reuse the stored key from raw data to catch cross-field drift.
                try:
                    data = self._read_raw(exact_path)
                    stored_key = self._raw_key(data, key)
                except Exception:
                    # Unreadable artifact — treat as missing.
                    missing.append(key.date)
                    continue

                if (self._stale_fields(key, stored_key)
                        or stored_key.code_hash != exact_path.name.split("__")[2]):
                    stale.append(key.date)
                    continue
                if data.get("schema_version") != CACHE_SCHEMA_VERSION:
                    stale.append(key.date)
                    continue
                if data.get("source") != CACHE_SOURCE_NAUTILUS_NATIVE:
                    stale.append(key.date)
                    continue
                # Raises CacheInvalidSnapshotError — a malformed payload is not
                # "stale" (rebuildable) but a named contract violation, so it
                # propagates immediately instead of joining the stale list.
                self._validate_snapshot_payload_structure(data)
            else:
                candidates = self._candidate_paths_for_date(key)
                if candidates:
                    # A file for this date exists but under a different key — stale.
                    stale.append(key.date)
                else:
                    missing.append(key.date)

        if missing:
            raise CacheMissError(
                "Missing nautilus_native cache day(s): "
                f"cache_dir={self.cache_dir} missing_dates={missing} "
                f"requested_dates={[key.date for key in keys]}"
            )
        if stale:
            raise CacheStaleError(
                "Stale nautilus_native cache day(s) detected in preflight: "
                f"cache_dir={self.cache_dir} stale_dates={stale} "
                f"requested_dates={[key.date for key in keys]} "
                "Rebuild the cache for these dates before evaluation."
            )

    def _iter_validated(self, keys: list[CacheKey]) -> Iterator[DayCache]:
        """Load and yield one validated day at a time, in *keys* order.

        *keys* is expected to already be chronologically sorted by the caller
        (``load_range_strict`` does this). Separate from ``load_range_strict`` on
        purpose: a generator function would defer the preflight to the first
        ``next()``, silently moving where the coverage errors are raised.
        """
        for key in keys:
            yield self.load_strict(key)

    def list_available(self) -> list[str]:
        """List cached dates sorted chronologically."""
        files = sorted(self.cache_dir.glob("*.pkl.gz"))
        return sorted({f.name.split("__", 1)[0].replace(".pkl.gz", "") for f in files})

    def check_integrity(
        self,
        current_code_hash: str,
        current_engine_order_hash: str | None = None,
    ) -> tuple[list[str], list[str], list[str]]:
        """Return (valid_dates, stale_dates, corrupt_dates) based on code/actor-order hash comparison.

        Args:
            current_code_hash: Hash of the indicator source files (from
                ``_compute_hash_for_backend_nautilus()``).
            current_engine_order_hash: Hash of the current ``FULL_ACTOR_ORDER``
                (from ``_engine_order_hash()``).  When provided, any stored file
                whose ``engine_order_hash`` differs raises ``CacheIntegrityError``
                — never silently classified as just stale.  Pass ``None`` to use
                legacy behavior (mismatch goes to stale list, no raise).

        Raises:
            CacheIntegrityError: When ``current_engine_order_hash`` is provided
                and one or more stored files have a different actor-order hash.
                This forces operator attention: the cache MUST be rebuilt, not
                silently skipped.  The full directory is scanned FIRST so the
                error names every affected date, instead of aborting on the
                first mismatch and discarding the rest of the scan.
        """
        valid: list[str] = []
        stale: list[str] = []
        corrupt: list[str] = []
        mismatches: list[tuple[str, str]] = []  # (date, stored_engine_order_hash)
        fallback = CacheKey("", "BTCUSDT", "", "", "compat_fixed_slippage", engine_order_hash="")
        for path in sorted(self.cache_dir.glob("*.pkl.gz")):
            if "__" not in path.name:
                continue
            try:
                data = self._read_raw(path)
                raw_key = self._raw_key(data, fallback)
            except Exception as exc:
                date = path.name.split("__", 1)[0]
                corrupt.append(date)
                _log.error(
                    "Corrupt cache artifact detected during integrity check: "
                    "path=%s date=%s exception=%s",
                    path,
                    date,
                    exc,
                )
                continue

            if current_engine_order_hash is not None and raw_key.engine_order_hash != current_engine_order_hash:
                mismatches.append((raw_key.date, raw_key.engine_order_hash))
                continue

            parts = path.name.split("__")
            is_valid = (len(parts) >= 3 and is_accepted_code_hash(current_code_hash, raw_key.code_hash)
                        and parts[2] == raw_key.code_hash)
            (valid if is_valid else stale).append(raw_key.date)

        if mismatches:
            mismatched_dates = sorted(date for date, _ in mismatches)
            details = ", ".join(
                f"date={date} stored_engine_order_hash={stored!r}"
                for date, stored in sorted(mismatches)
            )
            raise CacheIntegrityError(
                "Actor registration order changed — cached data is stale: "
                f"cache_dir={self.cache_dir} mismatched_dates={mismatched_dates} "
                f"current_engine_order_hash={current_engine_order_hash!r} ({details}) "
                "Action: delete this cache directory and rebuild with "
                "build_cache_nautilus.py --workers 8."
            )

        return sorted(valid), sorted(stale), sorted(corrupt)


def dates_missing_in_cache(
    *,
    storage: CacheStorage,
    dates: list[str],
    symbol: str,
    code_hash: str,
    actor_plan_hash: str,
    execution_mode: str,
) -> list[str]:
    """Return missing dates for idempotent incremental cache builds.

    A corrupt-but-present artifact is treated as missing (not cached) so an
    incremental build rebuilds it instead of leaving it silently broken forever.

    B3 (cribado-r3-residual-seams): this WIDENS the prior lenient
    existence/corruption-only semantics — a PRESENT-BUT-DEAD day (bars
    closed that day, but every published value is empty/None, per
    ``is_dead_day``) is now ALSO treated as missing and will be rebuilt by
    an idempotent incremental build, exactly like a corrupt-but-present
    artifact. No production caller currently depends on the old lenient
    behavior (only test callers exist today — ``test_incremental_build.py``
    and ``test_cache_corrupt_detection.py``); a legit day with ZERO
    snapshots (a genuine data-gap day) is NOT dead (``is_dead_day``'s own
    count-based discriminator) and stays correctly excluded from "missing".

    JD-R3 FIX 3 (cribado-r3-residual-seams, perf): collapsed the prior
    ``exists()`` + ``_is_corrupt()`` (full read via ``_read_raw``) followed
    by a SECOND full read via ``storage.load()`` into a single
    ``storage.load()`` call per date — same collapse WU-R2-FIX4 already
    established for ``_marker_is_valid`` in
    ``scripts/build_cache_range_driver.py``. ``load()`` subsumes
    ``_is_corrupt()`` (every exception path that makes ``_is_corrupt()``
    return True also makes ``load()`` return None, since both derive from
    the same ``_read_raw()``/``_raw_key()``/
    ``_validate_snapshot_payload_structure()`` calls) and also covers the
    not-exists / stale-sibling case (``load()`` returns None there too, the
    same outcome ``not storage.exists(key)`` already produced). So
    missing/corrupt/stale/dead all still collapse to "missing" here, with
    one read instead of two.
    """
    missing: list[str] = []
    for date in dates:
        key = CacheKey(
            date=date,
            symbol=symbol,
            code_hash=code_hash,
            actor_plan_hash=actor_plan_hash,
            execution_mode=execution_mode,
        )
        day = storage.load(key)
        if day is None or is_dead_day(day.snapshots):
            missing.append(date)
    return missing


# ── B3 PR1: Pre-flight Cache Coverage Check ──────────────────────────────────

@dataclass(frozen=True)
class CacheCoverageReport:
    """Result of a coverage pre-flight check for the Generator dispatch gate."""

    uncovered_dates: list[str]
    build_command: str
    resolved_context: CacheContext


def check_nautilus_cache_coverage(
    date_from: str,
    date_to: str,
    *,
    symbol: str = "btcusdt",
    cache_dir: Path = CACHE_DIR_DEFAULT,
    imbalance_warmup_enabled: bool = False,
    imbalance_warmup_lookback_days: int = 0,
) -> CacheCoverageReport:
    """Pre-flight: verify Nautilus-native cache covers every day in [date_from, date_to].

    Stale keys (wrong code_hash, actor_plan_hash, execution_mode) count as uncovered.
    Returns a CacheCoverageReport with the list of uncovered dates and the exact
    ``build_cache_nautilus.py`` command the operator must run to fill the gap.
    """
    actor_plan = actor_plan_with_imbalance_warmup(
        default_actor_plan_metadata(),
        enabled=imbalance_warmup_enabled,
        lookback_days=imbalance_warmup_lookback_days,
    )
    context = resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode="compat_fixed_slippage",
        actor_plan=actor_plan,
    )
    storage = CacheStorage(cache_dir)

    # Collect all dates in the range
    try:
        from datetime import date, timedelta
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)
    except (ValueError, TypeError):
        raise CacheContractError(
            f"Invalid date range: date_from={date_from} date_to={date_to}"
        )

    all_dates: list[str] = []
    current = start
    while current <= end:
        all_dates.append(current.isoformat())
        current += timedelta(days=1)

    # Check each date — use load() which returns None for missing AND stale.
    uncovered: list[str] = []
    for d in all_dates:
        # from_context takes engine_order_hash EXPLICITLY from the resolved context
        # instead of re-deriving it via the dataclass default_factory — keeps this
        # coverage preflight in lockstep with the builder/evaluator key assembly.
        key = CacheKey.from_context(context, date=d)
        day = storage.load(key)
        # D2 (cribado-r2-sibling-paths): a dead-but-readable day (bars closed
        # but every published value empty/None — see is_dead_day) must count
        # as UNCOVERED, not silently pass this pre-flight. Without this, the
        # verify gate (_run_verify_gate Stage 1) would write a done-marker
        # over a dead day and no relaunch would ever detect/heal it. A
        # legitimately empty day (day is present but has ZERO snapshots — no
        # 5m bar closed, e.g. a genuine data-gap day) is NOT dead —
        # is_dead_day's own count-based discriminator returns False for a
        # zero-snapshot list, so a genuine gap day stays correctly COVERED
        # here and is never mis-flagged as "dead" (false-trip safety, see
        # is_dead_day's docstring).
        if day is None or is_dead_day(day.snapshots):
            uncovered.append(d)

    # Build the exact CLI command for the missing range
    warmup_flag = (
        f" --imbalance-warmup-days {imbalance_warmup_lookback_days}"
        if imbalance_warmup_enabled else ""
    )
    if uncovered:
        first_missing = uncovered[0]
        last_missing = uncovered[-1]
        cmd = (
            f"python scripts/build_cache_nautilus.py "
            f"--from {first_missing} --to {last_missing}{warmup_flag}"
        )
    else:
        cmd = f"python scripts/build_cache_nautilus.py --from {date_from} --to {date_to}{warmup_flag}"

    return CacheCoverageReport(
        uncovered_dates=uncovered,
        build_command=cmd,
        resolved_context=context,
    )
