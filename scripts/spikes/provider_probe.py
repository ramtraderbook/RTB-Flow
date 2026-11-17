"""Operator helper for a short real-provider validation (plan V3, S18).

prepare: turn a classic run created with `start-run --db <temp db>` into a
         dry-run, flags-ON run that `auto-run --resume` can execute.
report:  print only non-secret per-iteration metrics of that run as JSON.

It never reads credentials and refuses the production DB or any path under data/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

FEATURES = {'exploration_progress_v1': True, 'memory_evidence_tiers_v1': True,
            'structured_strategy_draft_v1': True, 'hypothesis_critic_v1': True,
            'research_record_v1': True, 'quality_dashboard_v1': True}


def _safe_db(path: str) -> Path:
    db = Path(path).resolve()
    data = (ROOT / 'data').resolve()
    if db == data or data in db.parents or db.name == 'rtb_flow.db':
        raise SystemExit('[ERROR] refusing the production database or a path under data/')
    if not db.exists():
        raise SystemExit(f'[ERROR] database not found: {db}')
    return db


async def _prepare(args) -> None:
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    db = Database(str(_safe_db(args.db)))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        config = await storage.get_run_config_dict(args.run_id)
        if not config:
            raise SystemExit(f'[ERROR] run not found: {args.run_id}')
        config['use_nautilus'] = True
        config['designer'] = {'provider': args.provider, 'model': args.model, 'max_budget_usd': args.budget,
                              'target_passed': 99, 'max_failures': 5, 'patience': 10, 'dry_run': True,
                              'features': FEATURES, 'planner_mode': 'off'}
        cur = await db._conn.execute(
            "UPDATE generator_runs SET config_json=?, status='interrupted' WHERE run_id=? AND run_type='llm'",
            (json.dumps(config), args.run_id))
        await db._conn.commit()
        if cur.rowcount != 1:
            raise SystemExit('[ERROR] run is not a classic LLM run')
        print(json.dumps({'prepared': args.run_id, 'provider': args.provider, 'model': args.model,
                          'max_budget_usd': args.budget, 'dry_run': True, 'features': sorted(FEATURES)}))
    finally:
        await db.close()


async def _report(args) -> None:
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    db = Database(str(_safe_db(args.db)))
    await db.connect()
    try:
        rows = await GeneratorStorage(db).get_run_iterations(args.run_id)
        out = []
        for row in {r['iteration']: r for r in rows}.values():
            try:
                audit = json.loads(row.get('llm_audit_json') or '{}')
            except ValueError:
                audit = {}
            audit = audit if isinstance(audit, dict) else {}
            draft = audit.get('structured_draft') or {}
            out.append({'iteration': row['iteration'], 'outcome': row.get('outcome'),
                        'rejection_layer': row.get('rejection_layer'), 'cost_usd': row.get('cost_usd'),
                        'tokens_in': row.get('tokens_in'), 'tokens_out': row.get('tokens_out'),
                        'latency_ms': row.get('latency_ms'),
                        'structured_schema_ok': (draft.get('metrics') or {}).get('schema_success'),
                        'critic_issue_codes': [i.get('code') for i in audit.get('critic_issues') or []],
                        'critic_binding': (audit.get('critic_yaml_binding') or {}).get('status'),
                        'checkpoint': 'exploration_checkpoint' in audit})
        total = sum(float(r['cost_usd'] or 0) for r in out)
        print(json.dumps({'run_id': args.run_id, 'iterations': out, 'total_cost_usd': round(total, 6)},
                         ensure_ascii=False, indent=2))
    finally:
        await db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--db', required=True)
    p.add_argument('--run-id', required=True)
    p.add_argument('--provider', default='anthropic')
    p.add_argument('--model', default='claude-haiku-5-5')
    p.add_argument('--budget', type=float, default=0.40)
    r = sub.add_parser('report')
    r.add_argument('--db', required=True)
    r.add_argument('--run-id', required=True)
    args = parser.parse_args()
    if args.cmd == 'prepare' and not 0 < args.budget <= 0.5:
        raise SystemExit('[ERROR] --budget must be within (0, 0.5] USD for this probe')
    asyncio.run(_prepare(args) if args.cmd == 'prepare' else _report(args))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
