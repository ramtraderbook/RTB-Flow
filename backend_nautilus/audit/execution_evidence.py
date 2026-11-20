"""Deterministic, non-authoritative replay execution evidence."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from backend_nautilus.backtest.fill_model import fill_model_kwargs_from_probs
from backend_nautilus.audit.provenance import build_manifest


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
                'dataset_manifest_sha256': _sibling_manifest_sha256(Path(path)),
                'manifest_files': _sibling_manifest_files(Path(path)),
                'manifest_sha256': report.get('manifest_sha256'),
                'symbol': report.get('symbol'), 'date_from': report.get('date_from'),
                'date_to': report.get('date_to')}
    except (OSError, ValueError, UnicodeError):
        return {'status': 'UNREADABLE'}


def _sibling_manifest_files(report_path):
    try:
        manifest = json.loads((report_path.parent / 'source_manifest.json').read_bytes())
        files = manifest['files']
        if not isinstance(files, list) or build_manifest(files)['manifest_sha256'] != manifest['manifest_sha256']:
            return None
        return files
    except (OSError, ValueError, UnicodeError, KeyError, TypeError):
        return None


def _matches_inputs(quality, data_dir, symbol, date_from, date_to):
    from datetime import date, timedelta
    try:
        files = quality['manifest_files']
        if (not isinstance(files, list) or not files
                or build_manifest(files)['manifest_sha256'] != quality.get('dataset_manifest_sha256')):
            return False
        root = Path(data_dir).resolve()
        seen = set()
        for entry in files:
            relative = entry['path']
            path = (root / relative).resolve()
            if not path.is_relative_to(root) or relative in seen or not path.is_file():
                return False
            seen.add(relative)
            digest = hashlib.sha256()
            with path.open('rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() != entry['sha256'] or path.stat().st_size != entry['size']:
                return False
        day, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        if day > end:
            return False
        while day <= end:
            if f'{symbol}/aggTrades/{day.isoformat()}.parquet' not in seen:
                return False
            day += timedelta(days=1)
        return True
    except (OSError, ValueError, TypeError, KeyError):
        return False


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
                             data_quality=None, symbol='btcusdt'):
    """Build the sidecar from supplied facts, without I/O or mutation."""
    native = lane == 'nautilus_trade_fill'
    fill = fill_model_kwargs_from_probs(prob_fill_on_limit, prob_slippage, fill_model_seed) if native else None
    fills = {'model': ('nautilus_fill_model' if fill else 'default_certain_fill') if native else 'trade_simulator',
             'prob_fill_on_limit': fill['prob_fill_on_limit'] if fill else None,
             'prob_slippage': fill['prob_slippage'] if fill else None,
             'seed': fill['random_seed'] if fill else None, 'queue_position_observed': False}
    bound = bool(data_quality and data_quality.get('dataset_manifest_sha256')
                 and data_quality.get('dataset_manifest_sha256') == data_quality.get('manifest_sha256')
                 and data_quality.get('symbol') == symbol
                 and data_quality.get('date_from') == date_from and data_quality.get('date_to') == date_to
                 and _matches_inputs(data_quality, data_dir, symbol, date_from, date_to))
    if data_quality is None:
        integrity = {'status': 'NOT_AUDITED'}
    elif data_quality.get('status') == 'UNREADABLE':
        integrity = {'status': 'UNREADABLE'}
    elif not bound:
        integrity = {'status': 'UNBOUND', 'report_sha256': data_quality.get('report_sha256')}
    else:
        integrity = {key: data_quality.get(key, 'UNKNOWN') for key in ('status', 'report_sha256', 'l2_status')}
    quotes = {'source': 'synthetic_from_aggTrades', 'spread_observed': False,
              'note': 'bid=ask=last aggTrade (zero spread)'} if feed_bracket_quotes else {'source': 'none', 'spread_observed': False}
    return {'schema_version': '1.0',
            'run_identity': {'git_sha': git_sha, 'strategy_yaml_sha256': strategy_yaml_sha256,
                             'date_from': date_from, 'date_to': date_to, 'data_dir': str(data_dir),
                             'dataset_manifest_sha256': data_quality['dataset_manifest_sha256'] if bound else None},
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
