import pytest

from backend_nautilus.native.engine_provenance import ENGINE_DIR, source_sha256
from backend_nautilus.tests._engineering_r2_reader import REPO, observe_reads

from backend_nautilus.tests._engineering_r3_reader import BoundaryError, check_inventory, check_artifact, redact_dates


def test_terminal_inventory_refuses_unrecognized_objects():
    check_inventory('CANDIDATE_REJECTED', ['optimization', 'replay', 'wfo', 'true_wfo'], ['true_wfo'], [('WFO_PASSED', 'CANDIDATE_REJECTED')])
    for args in [
        ('WFO_PASSED', [], [], []),
        ('CANDIDATE_REJECTED', ['oos'], [], []),
        ('CANDIDATE_REJECTED', [], ['sensitivity'], []),
        ('CANDIDATE_REJECTED', [], [], [('WFO_PASSED', 'OOS_PASSED')]),
    ]:
        with pytest.raises(BoundaryError):
            check_inventory(*args)


def test_refuses_untrusted_and_reserved_paths(tmp_path):
    root = tmp_path / 'results'
    root.mkdir()
    safe = root / 'gate.json'
    safe.write_text('{}')
    assert check_artifact(safe, (root,)) == safe
    for path in (tmp_path / 'outside.json', root / 'oos' / 'gate.json', root / '..' / 'outside.json'):
        with pytest.raises(BoundaryError):
            check_artifact(path, (root,))


def test_actual_runtime_provenance_after_preload_under_observer(tmp_path):
    from backend_nautilus.campaign.true_wfo import runtime_engine_provenance

    expected = runtime_engine_provenance()
    with observe_reads((tmp_path,), REPO):
        assert runtime_engine_provenance() == expected


def test_native_source_hash_reads_exact_inputs_only(tmp_path):
    expected = source_sha256()
    with observe_reads((tmp_path,), REPO):
        assert source_sha256() == expected
    with pytest.raises(BoundaryError, match='forbidden read attempted'):
        with observe_reads((tmp_path,), REPO):
            with pytest.raises(BoundaryError):
                (ENGINE_DIR / 'src' / 'unlisted.rs').read_bytes()
            with pytest.raises(BoundaryError):
                (ENGINE_DIR / 'other.toml').read_bytes()


def test_replay_identity_reads_mmr_but_refuses_market_inputs(tmp_path):
    from backend_nautilus.campaign.oat_policy import replay_identity

    mmr = tmp_path / 'backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json'
    mmr.parent.mkdir(parents=True)
    mmr.write_text('{"synthetic": true}')
    script = tmp_path / 'scripts/run_backtest_nautilus.py'
    script.parent.mkdir()
    script.write_text('# synthetic')
    expected = replay_identity('2026-01-01', '2026-01-02', project_root=tmp_path)
    with observe_reads((), tmp_path):
        assert replay_identity('2026-01-01', '2026-01-02', project_root=tmp_path) == expected
    market = tmp_path / 'data/btcusdt/aggTrades/2026-01-01.parquet'
    market.parent.mkdir(parents=True)
    market.write_bytes(b'synthetic')
    with pytest.raises(BoundaryError):
        with observe_reads((), tmp_path):
            replay_identity('2026-01-01', '2026-01-02', project_root=tmp_path)
    with pytest.raises(BoundaryError, match='forbidden read attempted'):
        with observe_reads((), tmp_path):
            with pytest.raises(BoundaryError):
                (mmr.parent / 'other.json').read_bytes()


def test_r3_replay_identity_observer_is_narrow(tmp_path):
    from backend_nautilus.campaign.oat_policy import replay_identity
    from backend_nautilus.tests._engineering_r3_reader import observe_r3_reads

    source = tmp_path / 'backend_nautilus' / 'module.py'
    source.parent.mkdir(parents=True)
    source.write_text('# synthetic')
    script = tmp_path / 'scripts' / 'run_backtest_nautilus.py'
    script.parent.mkdir()
    script.write_text('# synthetic')
    for sub in ('aggTrades', 'klines_1m', 'net_positions', 'oi_history', 'liquidations'):
        market = tmp_path / 'data/btcusdt' / sub / '2026-07-25.parquet'
        market.parent.mkdir(parents=True)
        market.write_bytes(b'synthetic')
    funding = tmp_path / 'data/btcusdt/funding_rate/funding_rates.json'
    funding.parent.mkdir(parents=True)
    funding.write_text('{}')
    expected = replay_identity('2026-07-25', '2026-08-31', project_root=tmp_path)
    with observe_r3_reads((), tmp_path):
        assert replay_identity('2026-07-25', '2026-08-31', project_root=tmp_path) == expected
    with pytest.raises(BoundaryError):
        with observe_r3_reads((), tmp_path):
            replay_identity('2026-07-24', '2026-08-31', project_root=tmp_path)
    with pytest.raises(BoundaryError):
        with observe_r3_reads((), tmp_path):
            market.read_bytes()
    with pytest.raises(BoundaryError):
        with observe_r3_reads((), tmp_path):
            funding.read_bytes()


def test_redacts_dates_recursively():
    assert redact_dates({'2026-07-25': ['2026-08-31T12:00Z']}) == {'[date]': ['[date]T12:00Z']}
