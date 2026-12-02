"""Conservative search-cost accounting derived from persisted gate evidence."""
from __future__ import annotations

import hashlib
import json
import uuid

from backend_nautilus.campaign.store import _open_db

# Version of the persisted `search_cost` identity payload written by the driver.
IDENTITY_VERSION = 2

# Producer-only settings do not describe an independently searched candidate.
_STAGE_METADATA = frozenset(('execution_mode', 'exit_model', 'companion_sha256',
                             'latency_model_ms', 'maker_fees_pct', 'fill_model',
                             'funding_modeled', 'liquidation_modeled', 'total_funding',
                             'mmr_table_version', 'mmr_table_unverified'))

_DDL = '''CREATE TABLE IF NOT EXISTS campaign_search_attempts (
    attempt_id TEXT PRIMARY KEY, campaign_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
    config_sha256 TEXT NOT NULL, stage_family TEXT NOT NULL, window_kind TEXT NOT NULL,
    window_digest TEXT NOT NULL, gate_result_id INTEGER NOT NULL, outcome TEXT NOT NULL,
    recorded_at_ms INTEGER NOT NULL, config_complete INTEGER NOT NULL,
    UNIQUE(campaign_id, config_sha256, stage_family, window_digest))'''


def execution_config_from_metrics(payload):
    """Use the same report projection for gate and optimization evidence."""
    excluded = {'execution_mode', 'exit_model', 'strategy', 'strategy_yaml_sha256',
                                'date_from', 'date_to', 'result_class', 'total_trades',
                                'entry_signal_count', 'entry_signal_observations',
                                'cache_source', 'cache_stats', 'gate_status', 'gate_metadata',
                                'initial_capital', 'final_capital', 'total_pnl', 'total_pnl_pct',
                                'winners', 'losers', 'win_rate', 'gross_profit', 'gross_loss',
                                'profit_factor', 'avg_win', 'avg_loss', 'avg_trade', 'expectancy',
                                'avg_rr', 'max_consecutive_wins', 'max_consecutive_losses',
                                'max_drawdown_pct', 'max_drawdown_abs', 'max_drawdown_abs_peak',
                                'liquidated', 'equity_floor_masked', 'avg_duration_seconds',
                                'avg_winner_duration_seconds', 'avg_loser_duration_seconds',
                                'median_duration_seconds', 'median_winner_duration_seconds',
                                'median_loser_duration_seconds', 'sharpe_ratio', 'sortino_ratio',
                                'sqn', 'sharpe_ratio_compound', 'sortino_ratio_compound',
                                'sqn_compound', 'calmar_ratio', 'total_fees', 'max_stagnation_days',
                                'by_convergence_score', 'by_exit_reason', 'by_market_mode',
                                'macro_trade_entry_decision_counts', 'liquidation_halts',
                                'macro_evaluation_decision_counts', 'last_macro_evaluation_decision',
                                'funding_table_retrieved_at', 'funding_windows_charged',
                                'funding_windows_missing', 'funding_windows_skipped_inflight',
                                'funding_windows_skipped_no_qty', 'funding_ambiguous_charged',
                                'funding_total', 'funding_recon_delta', 'funding_reconciled',
                                'funding_table_error', 'funding_coverage', 'liq_guard_skips_funding_depleted',
                                'native_fill_model', 'native_fee_model', 'native_avg_entry_fill_delta',
                                'native_avg_exit_fill_delta', 'execution_quality', 'native_total_trades_exported',
                                'native_closed_trades_for_metrics', 'native_open_trades', 'max_drawdown_pct_mtm',
                                'max_drawdown_abs_mtm', 'same_bar_sl_tp', 'same_bar_reentries',
                                'breach_but_escaped', 'liquidation_flatten_failed', 'liq_table_error',
                                'native_fills_count', 'commission_events_total', 'zero_latency_baseline',
                                'execution_haircut', 'total_pnl_haircut',
                                'total_pnl_pct_haircut', 'profit_factor_haircut', 'win_rate_haircut',
                                'sharpe_ratio_haircut', 'sortino_ratio_haircut', 'parity_report',
                                'reconciliation', 'actor_plan', 'indicator_coverage', 'validation_status',
                                'is_promotable', 'days_requested', 'days_covered', 'days_missing'}
    return {key: value for key, value in payload.items() if key not in excluded}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _optimization_attempts(row):
    """One conservative trial per recorded dispatch, including failed runs."""
    try:
        details = json.loads(row['details_json'])
        if not isinstance(details, dict):
            raise ValueError('optimization details must be an object')
        if 'dispatches' not in details and isinstance(details.get('details'), dict):
            details = details['details']
        dispatches = details['dispatches']
        if not isinstance(dispatches, list):
            raise ValueError('optimization dispatches must be a list')
        for index, point in enumerate(dispatches):
            if not isinstance(point, dict):
                raise ValueError('invalid optimization dispatch')
            phase, point_id = point.get('phase'), point.get('point_id')
            start, end = point.get('window_from'), point.get('window_to')
            config, yaml_sha = point.get('execution_config'), point.get('yaml_sha256')
            if (phase not in ('cribado', 'replay') or not isinstance(point_id, str) or not point_id
                    or not isinstance(yaml_sha, str) or not yaml_sha
                    or not isinstance(start, str) or not isinstance(end, str)
                    or not row['is_from'] <= start <= end <= row['is_to']
                    or not isinstance(config, dict) or not config):
                raise ValueError('invalid optimization dispatch identity')
            # Same configuration tested again (an identical retry) is the same trial,
            # so the identity excludes the gate row and dispatch position (post-JD
            # follow-up to JD-A-106/B-104).
            if (point.get('identity_version') == IDENTITY_VERSION
                    and point.get('config_complete') is True
                    and all(config.get(key) is not None for key in ('capital', 'leverage', 'slippage_pct', 'fees_pct'))):
                identity = {'yaml_sha256': yaml_sha, 'window_from': start, 'window_to': end,
                            'execution_config': {key: value for key, value in config.items() if key not in _STAGE_METADATA}}
            else:
                identity = {'optimization_dispatch': True,
                            'point_id': point_id, 'phase': phase, 'yaml_sha256': yaml_sha,
                            'window_from': start, 'window_to': end, 'execution_config': config}
            yield (uuid.uuid4().hex, row['campaign_id'], row['candidate_id'], _digest(identity),
                   phase, 'IS', _digest([start, end]), row['id'], row['verdict'],
                   row['produced_at_ms'], 1)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f'invalid optimization search-cost evidence: {exc}') from exc


def _attempts(conn, campaign_id):
    rows = conn.execute('''SELECT g.*, c.yaml_sha256, p.is_from, p.is_to, target.is_from AS target_from, target.is_to AS target_to
        FROM campaign_gate_results g JOIN campaign_candidates c ON c.candidate_id=g.candidate_id AND c.campaign_id=g.campaign_id
        JOIN campaigns p ON p.campaign_id=g.campaign_id
        JOIN campaigns target ON target.campaign_id=? AND target.symbol=p.symbol
        WHERE p.is_from <= target.is_to AND p.is_to >= target.is_from
        AND ((g.gate_id IN ('cribado','replay') AND g.verdict IN ('PASS','FAIL','INCONCLUSIVE'))
             OR g.gate_id = 'optimization') ORDER BY g.id''', (campaign_id,))
    for row in rows:
        if row['gate_id'] == 'optimization':
            yield from _optimization_attempts(row)
            continue
        try:
            details = json.loads(row['details_json'])
            data = details.get('search_cost', {})
            if not isinstance(data, dict):
                data = {}
        except (ValueError, TypeError, AttributeError):
            data = {}
        start, end = data.get('window_from'), data.get('window_to')
        if isinstance(start, str) and isinstance(end, str):
            if not (row['is_from'] <= start <= end <= row['is_to']):
                start = end = None
        else:
            start = end = None
        # Solo la identidad v2 (reporte completo menos metadata de corrida) puede
        # fusionar trials; payloads sin version pueden omitir settings que los
        # distinguen, asi que cuentan solos (keyed por gate_result_id).
        config = data.get('execution_config') if data.get('identity_version') == IDENTITY_VERSION else None
        # Earlier dual-Replay receipts included the exit model in v2 identity;
        # it is validation evidence, not an additional search configuration.
        if isinstance(config, dict):
            config = {key: value for key, value in config.items() if key not in _STAGE_METADATA}
        yaml_sha = data.get('yaml_sha256') or row['yaml_sha256']
        complete = (data.get('config_complete') is True and isinstance(config, dict)
                    and bool(config) and isinstance(yaml_sha, str) and bool(yaml_sha)
                    and start is not None)
        identity = {'yaml_sha256': yaml_sha, 'window_from': start, 'window_to': end}
        if isinstance(config, dict) and config:
            identity['execution_config'] = config
        else:
            identity['gate_result_id'] = row['id']
        try:
            config_hash = _digest(identity)
        except (TypeError, ValueError):
            complete = False
            config_hash = _digest({'gate_result_id': row['id']})
        yield (uuid.uuid4().hex, row['campaign_id'], row['candidate_id'], config_hash,
               row['gate_id'], 'IS', _digest([start, end]), row['id'], row['verdict'],
               row['produced_at_ms'], int(complete))


def projection(conn, campaign_id):
    """Calculate the same projection from atomic evidence without writing in read snapshots."""
    attempts = list(_attempts(conn, campaign_id))
    by_stage = {stage: len({a[3] for a in attempts if a[4] == stage}) for stage in ('cribado', 'replay')}
    return {'trials': len({a[3] for a in attempts}), 'by_stage_family': by_stage}


class SearchCostStore:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        conn = _open_db(self.db_path)
        try:
            conn.execute(_DDL)
        finally:
            conn.close()

    def record_attempt(self, campaign_id):
        """Idempotently materialize all eligible committed gate results."""
        conn = _open_db(self.db_path)
        try:
            conn.execute('BEGIN IMMEDIATE')
            for attempt in _attempts(conn, campaign_id):
                conn.execute('INSERT OR IGNORE INTO campaign_search_attempts VALUES (?,?,?,?,?,?,?,?,?,?,?)', attempt)
            conn.execute('COMMIT')
        except BaseException:
            conn.execute('ROLLBACK')
            raise
        finally:
            conn.close()

    def count_trials(self, campaign_id):
        return self.summary(campaign_id)['trials']

    def summary(self, campaign_id):
        self.record_attempt(campaign_id)
        conn = _open_db(self.db_path, read_only=True)
        try:
            return projection(conn, campaign_id)
        finally:
            conn.close()
