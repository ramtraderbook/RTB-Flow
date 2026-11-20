"""Deterministic, non-authoritative replay execution evidence."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from backend_nautilus.backtest.fill_model import fill_model_kwargs_from_probs


def read_data_quality_report(path):
    """Read an optional report without making it a replay gate."""
    if path is None:
        return None
    try:
        raw = Path(path).read_bytes()
        report = json.loads(raw)
        if not isinstance(report, dict) or not isinstance(report.get('l2', {}), dict):
            raise ValueError('invalid data quality report')
        return {'status': report.get('status', 'UNKNOWN'),
                'report_sha256': hashlib.sha256(raw).hexdigest(),
                'l2_status': report.get('l2', {}).get('status', 'UNKNOWN'),
                'dataset_manifest_sha256': _sibling_manifest_sha256(Path(path))}
    except (OSError, ValueError, UnicodeError):
        return {'status': 'UNREADABLE'}


def _sibling_manifest_sha256(report_path):
    """``manifest_sha256`` of the ``source_manifest.json`` written beside the report, if any."""
    try:
        manifest = json.loads((report_path.parent / 'source_manifest.json').read_bytes())
        value = manifest.get('manifest_sha256') if isinstance(manifest, dict) else None
        return value if isinstance(value, str) else None
    except (OSError, ValueError, UnicodeError):
        return None


def build_execution_evidence(*, metrics, lane, date_from, date_to, data_dir,
                             git_sha, strategy_yaml_sha256, feed_bracket_quotes,
                             prob_fill_on_limit=None, prob_slippage=None, fill_model_seed=42,
                             latency_ms=0.0, insert_latency_ms=0.0, cancel_latency_ms=0.0,
                             slippage_pct=None, maker_fees_pct=None, fees_pct=None,
                             data_quality=None):
    """Build the sidecar from supplied facts, without I/O or mutation."""
    native = lane == 'nautilus_trade_fill'
    fill = fill_model_kwargs_from_probs(prob_fill_on_limit, prob_slippage, fill_model_seed) if native else None
    fills = {'model': ('nautilus_fill_model' if fill else 'default_certain_fill') if native else 'trade_simulator',
             'prob_fill_on_limit': fill['prob_fill_on_limit'] if fill else None,
             'prob_slippage': fill['prob_slippage'] if fill else None,
             'seed': fill['random_seed'] if fill else None, 'queue_position_observed': False}
    integrity = {'status': 'NOT_AUDITED'} if data_quality is None else {
        key: value for key, value in data_quality.items() if key != 'dataset_manifest_sha256'
    }
    quotes = {'source': 'synthetic_from_aggTrades', 'spread_observed': False,
              'note': 'bid=ask=last aggTrade (zero spread)'} if feed_bracket_quotes else {'source': 'none', 'spread_observed': False}
    return {'schema_version': '1.0',
            'run_identity': {'git_sha': git_sha, 'strategy_yaml_sha256': strategy_yaml_sha256,
                             'date_from': date_from, 'date_to': date_to, 'data_dir': str(data_dir),
                             'dataset_manifest_sha256': (data_quality or {}).get('dataset_manifest_sha256')},
            'lane': lane, 'exit_model': metrics.get('exit_model', 'UNKNOWN'), 'quotes': quotes,
            'fills': fills,
            'latency': {'model': 'ASSUMED_ZERO' if not any((latency_ms, insert_latency_ms, cancel_latency_ms)) else 'ASSUMED_CONSTANT',
                        'latency_ms': latency_ms, 'insert_latency_ms': insert_latency_ms,
                        'cancel_latency_ms': cancel_latency_ms, 'data_receipt': 'UNAVAILABLE', 'order_submit_ack': 'UNAVAILABLE'},
            'economic_outputs': {'raw_pnl_source': 'native_ledger' if native else 'trade_simulator',
                                 'haircut_is_posthoc': native, 'slippage_pct': slippage_pct,
                                 'maker_fees_pct': maker_fees_pct, 'fees_pct': fees_pct},
            'funding': {'modeled': metrics.get('funding_modeled') if metrics.get('funding_modeled') is not None else 'UNKNOWN'},
            'liquidation': {'modeled': metrics.get('liquidation_modeled') if metrics.get('liquidation_modeled') is not None else 'UNKNOWN'},
            'data_integrity': integrity, 'paper_parity': {'structural': 'UNKNOWN', 'economic': 'NOT_MEASURED'},
            'promotion_authority': False, 'result_class_original': metrics.get('result_class')}


def write_execution_evidence(output_dir, evidence):
    text = json.dumps(evidence, sort_keys=True, indent=2, allow_nan=False) + '\n'
    (Path(output_dir) / 'execution_evidence.json').write_text(text, encoding='utf-8', newline='\n')
