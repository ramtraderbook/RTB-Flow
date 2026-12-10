"""Independent regressions for true-WFO evidence binding."""
import hashlib
import json

import pytest

from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml


def test_followup_base_cannot_be_relabelled_as_no_promotion():
    base, winner = b'base', b'winner'
    base_hash = hashlib.sha256(base).hexdigest()
    winner_hash = hashlib.sha256(winner).hexdigest()

    class Store:
        def _promotion_history(self, candidate_id):
            return [{'campaign_id': 'c', 'candidate_id': 'd',
                     'previous_config_id': 'base', 'config_id': 'winner'}]

        def list_gate_results(self, candidate_id):
            return [{'gate_id': 'optimization', 'verdict': 'PASS',
                     'details_json': json.dumps({'base_config_id': 'winner', 'winner_config_id': 'winner'})}]

        def _promotion_link(self, campaign_id, candidate_id):
            return {'config_id': 'winner'}

        def _get_strategy_config(self, config_id):
            return {'version_id': {'base': base_hash, 'winner': winner_hash}[config_id]}

        def get_strategy_version(self, version_id):
            return {'yaml_bytes': {base_hash: base, winner_hash: winner}[version_id]}

    with pytest.raises(ValueError):
        pre_mint_base_yaml(Store(), 'c', 'd', winner, winner_hash)


def test_verified_forward_trades_are_never_read_twice(tmp_path):
    from pathlib import Path
    from backend_nautilus.campaign import true_wfo
    from backend_nautilus.tests.test_campaign_true_wfo_driver import _stage_fixture, PROVENANCE

    folds = _stage_fixture(tmp_path, forward=18)
    read = lambda path: Path(path).read_bytes()
    base_hash = hashlib.sha256(b'fixture').hexdigest()
    evidence = true_wfo.build_stage_evidence(campaign_id='c', candidate_id='d',
        yaml_sha256=base_hash, plan_sha256='plan', folds=folds, initial_capital=500, read_bytes=read)
    evidence.update(base_yaml_sha256=base_hash, engine_provenance=PROVENANCE)
    expected = {'campaign_id': 'c', 'candidate_id': 'd', 'yaml_sha256': base_hash,
        'base_yaml_sha256': base_hash, 'plan_sha256': 'plan', 'grid_points': folds[0]['points'],
        'shortlist_k': 2, 'shortlist_policy': 'cribado-rank-v2', 'min_trades': 10, 'economics': {},
        'fold_windows': [{'train_window': f['train_window'], 'forward_window': f['forward_window']} for f in folds]}
    target = folds[0]['forward_native']['trades']['path']
    calls = []
    def substituted(path):
        if path == target:
            calls.append(path)
            if len(calls) > 1:
                trades = json.loads(read(path))
                for trade in trades:
                    trade['pnl_net'] = -10000
                return json.dumps(trades).encode()
        return read(path)
    assert true_wfo.verify_stage_evidence(evidence, expected=expected, read_bytes=substituted,
                                          initial_capital=500) == (True, 'PASS', '')
    assert len(calls) == 1
