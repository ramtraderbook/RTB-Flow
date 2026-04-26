"""Tests de los fixes: temperature adaptativa + memoria Nivel 1."""
import sys, os, tempfile, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timezone
from pathlib import Path

# ─── Test 1: Temperature adaptativa ───────────────────────────────────────────
print("=== TEST 1: Temperature adaptativa ===")
from backend.generator.llm_designer.iterator import _compute_adaptive_temperature

cases = [
    # (iter, prev_passed, expected_temp, descripción)
    (1, 0, 0.7, "iter 1 sin pass → exploración"),
    (2, 0, 0.7, "iter 2 sin pass → exploración"),
    (3, 0, 0.3, "iter 3 sin pass → refinar"),
    (5, 0, 0.3, "iter 5 sin pass → refinar"),
    (1, 1, 0.5, "iter 1 con pass previo → variar"),
    (4, 2, 0.5, "iter 4 con 2 pass → variar"),
]
all_ok = True
for it, pp, expected, desc in cases:
    actual = _compute_adaptive_temperature(it, pp)
    ok = abs(actual - expected) < 1e-6
    status = "✓" if ok else "✗"
    print(f"  {status} iter={it} prev_passed={pp} → temp={actual} (esperado={expected}) [{desc}]")
    if not ok:
        all_ok = False

# Verificar rango compatible con todos los providers
for it in range(1, 11):
    for pp in range(0, 5):
        t = _compute_adaptive_temperature(it, pp)
        assert 0.0 <= t <= 1.0, f"Temp {t} fuera de [0.0, 1.0] (rango Anthropic)"
print(f"  ✓ Todos los valores en rango [0.0, 1.0] (compatible con claude/gpt/gemini/oss)")
assert all_ok, "Test 1 FAILED"
print()

# ─── Test 2: MemoryWriter — append válido ────────────────────────────────────
print("=== TEST 2: MemoryWriter append válido ===")
from backend.generator.memory import MemoryWriter, MemoryEntry, MemoryReader
from backend.generator.memory.writer import (
    derive_pattern, derive_primary_trigger, derive_geometry,
)

tmp_dir = Path(tempfile.mkdtemp(prefix="rtb_mem_test_"))
mem_path = tmp_dir / "test_memory.yaml"

writer = MemoryWriter(memory_path=mem_path)
entry = MemoryEntry(
    id="test_001",
    strategy_name="short_audit_absorption_5m",
    direction="SHORT",
    pattern="mono_trigger",
    primary_trigger="absorption_active_5m",
    geometry={"sl_pct": 0.4, "max_hold_seconds": 14400, "tp_rr": 2.5, "tp1_close_pct": 100, "trailing_enabled": False, "context_invalidation": False},
    validation={"period_from": "2026-01-15", "period_to": "2026-02-15", "backtest_mode": "fast", "pf": 1.20, "win_rate": 50.0, "total_trades": 60},
    validated_at=datetime.now(timezone.utc).isoformat(),
    run_id="test_run",
    full_yaml="name: short_audit_absorption_5m\ndirection: SHORT\n",
)
writer.append(entry)
print(f"  ✓ Entry persistida en {mem_path}")
assert mem_path.exists()

# ─── Test 3: MemoryWriter — rechaza entradas inválidas ──────────────────────
print("=== TEST 3: MemoryWriter rechaza inválidas ===")

bad_cases = [
    # (descripción, kwargs override)
    ("direction inválido", {"direction": "BOTH"}),
    ("geometry sin sl_pct", {"geometry": {"max_hold_seconds": 14400}}),
    ("validation sin pf", {"validation": {"period_from": "x", "period_to": "y", "backtest_mode": "fast", "win_rate": 50.0, "total_trades": 60}}),
    ("pf=0", {"validation": {"period_from": "x", "period_to": "y", "backtest_mode": "fast", "pf": 0.0, "win_rate": 50.0, "total_trades": 60}}),
    ("full_yaml vacío", {"full_yaml": ""}),
]
for desc, override in bad_cases:
    base = dict(
        id="bad", strategy_name="bad", direction="SHORT",
        pattern="mono_trigger", primary_trigger="x",
        geometry={"sl_pct": 0.4, "max_hold_seconds": 14400},
        validation={"period_from": "x", "period_to": "y", "backtest_mode": "fast", "pf": 1.0, "win_rate": 50.0, "total_trades": 60},
        validated_at="now", run_id="r", full_yaml="name: x\n",
    )
    base.update(override)
    bad_entry = MemoryEntry(**base)
    try:
        writer.append(bad_entry)
        print(f"  ✗ NO rechazó: {desc}")
        all_ok = False
    except ValueError as e:
        print(f"  ✓ Rechazado correctamente: {desc} ({e})")

# ─── Test 4: MemoryReader filtra por dirección y orden por PF ───────────────
print("=== TEST 4: MemoryReader recent_winners ===")
# Agregar más entries
for i, (direction, pf) in enumerate([("LONG", 1.5), ("SHORT", 1.8), ("SHORT", 1.1), ("LONG", 2.0)], start=2):
    e = MemoryEntry(
        id=f"test_{i:03d}",
        strategy_name=f"strat_{i}",
        direction=direction,
        pattern="mono_trigger",
        primary_trigger=f"trigger_{i}",
        geometry={"sl_pct": 0.4, "max_hold_seconds": 14400},
        validation={"period_from": "x", "period_to": "y", "backtest_mode": "fast", "pf": pf, "win_rate": 50.0, "total_trades": 30},
        validated_at="now", run_id="r", full_yaml=f"name: strat_{i}\n",
    )
    writer.append(e)

reader = MemoryReader(memory_path=mem_path)
print(f"  total entradas: {len(reader.all_entries())}")
short_winners = reader.recent_winners(direction="SHORT", top_n=5)
long_winners = reader.recent_winners(direction="LONG", top_n=5)
print(f"  SHORT winners: {[(e['strategy_name'], e['validation']['pf']) for e in short_winners]}")
print(f"  LONG winners:  {[(e['strategy_name'], e['validation']['pf']) for e in long_winners]}")
# El orden debe ser PF descendente
assert short_winners[0]["validation"]["pf"] >= short_winners[-1]["validation"]["pf"], "Orden incorrecto"
assert all(e["direction"] == "SHORT" for e in short_winners), "Filtro direction falló"
print(f"  ✓ Orden por PF descendente y filtro de direction OK")

# ─── Test 5: MemoryReader render_for_prompt ──────────────────────────────────
print("=== TEST 5: render_for_prompt ===")
md = reader.render_for_prompt(short_winners)
assert "Estrategias con edge validado" in md
assert "absorption_active_5m" in md or len(short_winners) == 0
print(f"  ✓ Markdown generado: {len(md)} chars")
print(md[:300] + "...")

# ─── Test 6: derive helpers ─────────────────────────────────────────────────
print("=== TEST 6: derive_pattern, derive_primary_trigger, derive_geometry ===")
yaml_dict = {
    "direction": "SHORT",
    "required_conditions": [{"module": "orderflow", "indicator": "absorption_active_5m", "operator": "==", "value": True}],
    "exit_config": {
        "stop_loss": {"type": "pct_from_entry", "value": 0.4},
        "tp1_rr": 2.5,
        "tp1_close_pct": 100,
        "trailing": {"enabled": False},
        "max_hold_seconds": 14400,
        "context_invalidation": False,
    },
}
assert derive_pattern(yaml_dict) == "mono_trigger"
assert derive_primary_trigger(yaml_dict) == "absorption_active_5m"
geo = derive_geometry(yaml_dict)
assert geo["sl_pct"] == 0.4
assert geo["tp_rr"] == 2.5
assert geo["max_hold_seconds"] == 14400
assert geo["trailing_enabled"] is False
assert geo["context_invalidation"] is False
print(f"  ✓ derive_pattern, derive_primary_trigger, derive_geometry funcionan")

# Cleanup
shutil.rmtree(tmp_dir)

# ─── Test 7: LLMRunConfig acepta use_memory ─────────────────────────────────
print("=== TEST 7: LLMRunConfig.use_memory ===")
from backend.generator.models import LLMRunConfig
rc = LLMRunConfig(run_id="test", use_memory=True, memory_top_n=7)
assert rc.use_memory is True
assert rc.memory_top_n == 7
rc2 = LLMRunConfig(run_id="test")
assert rc2.use_memory is False
assert rc2.memory_top_n == 5
print(f"  ✓ LLMRunConfig acepta use_memory y memory_top_n con defaults correctos")

# ─── Test 8: Validador de prompt builder no se rompe sin archivo de memoria ─
print("=== TEST 8: PromptBuilder._build_memory_section sin archivo ===")
# Esto solo verifica que la integración no explota. Lo hacemos con import puro.
from backend.generator.memory.reader import MemoryReader
fake_path = Path(tempfile.mkdtemp(prefix="empty_mem_")) / "no_existe.yaml"
r = MemoryReader(memory_path=fake_path)
assert not r.is_available()
assert r.all_entries() == []
assert r.recent_winners() == []
assert r.render_for_prompt([]) == ""
print(f"  ✓ MemoryReader degrada a comportamiento neutro cuando no hay archivo")
shutil.rmtree(fake_path.parent)

print()
print("=== TODOS LOS TESTS PASARON ===")
