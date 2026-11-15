import hashlib
import sqlite3
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def ctx(tmp_path):
    path = tmp_path / 'campaign.db'
    with CampaignStore(str(path), busy_timeout_ms=100) as store:
        store.ensure_schema()
        brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
                              reference_capital=1000, sizing={}, execution={},
                              is_from='2026-01-01', is_to='2026-02-01',
                              oos_from='2026-02-02', oos_to='2026-03-01',
                              parameters={}, logic='test')
        data = b'name: test\nparameters: {period: 5}\n'
        version = library.import_strategy_version(store, 'test', data, hashlib.sha256(data).hexdigest())
        config = library.register_strategy_config(store, version, brief)
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                              symbol=brief.symbol, brief_json=brief.to_json(),
                              is_from=brief.is_from, is_to=brief.is_to,
                              oos_from=brief.oos_from, oos_to=brief.oos_to)
        yield store, config, version, brief, path


def attach(store, config, campaign='c', candidate='d'):
    return library.attach_config_to_candidate(store, config, campaign, candidate)


def corrupt(path, sql, args=()):
    with sqlite3.connect(str(path)) as conn:
        conn.execute(sql, args)


def bytes_of(path):
    return tuple(p.read_bytes() if p.exists() else None for p in
                 (path, path.with_name(path.name + '-wal')))


def test_request_idempotence_and_existing_state(ctx):
    store, config, version, brief, path = ctx
    before = (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
              list(store.list_transitions('d')), store.get_strategy_version(version))
    link = attach(store, config)
    assert link == {'config_id': config, 'campaign_id': 'c', 'candidate_id': 'd',
                    'status': 'REQUESTED_UNVERIFIED'}
    files = bytes_of(path)
    assert attach(store, config) == link
    assert bytes_of(path) == files
    assert library.get_config_candidate_link(store, config, 'd') == link
    assert library.get_config_candidate_link(store, config, 'missing') is None
    assert library.list_config_candidate_links(store, config) == [link]
    assert (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
            list(store.list_transitions('d')), store.get_strategy_version(version)) == before
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='IDEA',
                                      to_state='GENERATED', ts_ms=2, actor='owner')
    assert [r['id'] for r in store.list_transitions('d')] == [1]


@pytest.mark.parametrize('ids', [('missing', 'c', 'd'), ('config', 'missing', 'd'),
                                  ('config', 'c', 'missing'), ('config', 'other', 'd')])
def test_missing_and_crosslinked_refs_preserve(ctx, ids):
    store, config, _, _, path = ctx
    before = bytes_of(path)
    with pytest.raises(ValueError):
        attach(store, config if ids[0] == 'config' else ids[0], ids[1], ids[2])
    assert bytes_of(path) == before
    assert library.list_config_candidate_links(store, config) == []


def test_missing_candidate_identity_does_not_resolve_first_link(ctx):
    store, config, _, _, path = ctx
    attach(store, config)
    before = bytes_of(path)
    with pytest.raises(ValueError, match='candidate identity'):
        library.get_config_candidate_link(store, config, None)
    assert bytes_of(path) == before
    assert len(library.list_config_candidate_links(store, config)) == 1


def test_conflict_and_drift(ctx):
    store, config, version, brief, path = ctx
    attach(store, config)
    other = library.register_strategy_config(store, version, replace(brief, logic='other'))
    before = bytes_of(path)
    with pytest.raises(ValueError):
        attach(store, other)
    assert bytes_of(path) == before
    corrupt(path, 'UPDATE campaigns SET symbol = ?', ('bad',))
    for operation in (lambda: library.get_config_candidate_link(store, config, 'd'),
                      lambda: library.list_config_candidate_links(store, config),
                      lambda: attach(store, config)):
        with pytest.raises(ValueError):
            operation()


@pytest.mark.parametrize('column,value', [('brief_json', '{}'), ('symbol', 'ETHUSDT'),
                                           ('is_from', '2026-01-02'), ('is_to', '2026-01-31'),
                                           ('oos_from', '2026-02-03'), ('oos_to', '2026-02-28')])
def test_campaign_drift_refused(ctx, column, value):
    store, config, _, _, path = ctx
    attach(store, config)
    corrupt(path, f'UPDATE campaigns SET {column} = ?', (value,))
    with pytest.raises(ValueError):
        library.list_config_candidate_links(store, config)


def test_hash_and_inferred_parameters(ctx):
    store, config, version, _, path = ctx
    attach(store, config)
    corrupt(path, 'UPDATE campaign_candidates SET params_json = ?', ('{"period": 5}',))
    assert library.get_config_candidate_link(store, config, 'd')['status'] == 'REQUESTED_UNVERIFIED'
    corrupt(path, 'UPDATE campaign_candidates SET yaml_sha256 = ?', (version,))
    assert library.get_config_candidate_link(store, config, 'd')['status'] == 'YAML_HASH_MATCH'
    corrupt(path, 'UPDATE campaign_candidates SET params_json = ?', ('{"period": 6}',))
    with pytest.raises(ValueError):
        library.list_config_candidate_links(store, config)
    corrupt(path, 'UPDATE campaign_candidates SET yaml_sha256 = ?', ('bad',))
    with pytest.raises(ValueError):
        library.get_config_candidate_link(store, config, 'd')


def test_no_mapping_does_not_claim_derivation(ctx):
    store, _, _, brief, path = ctx
    data = b'name: no-parameters\n'
    version = library.import_strategy_version(store, 'other', data, hashlib.sha256(data).hexdigest())
    config = library.register_strategy_config(store, version, brief)
    corrupt(path, 'UPDATE campaign_candidates SET yaml_sha256 = ?, params_json = ?', (version, '{"inferred": 9}'))
    assert attach(store, config)['status'] == 'YAML_HASH_MATCH'


def test_corrupt_version_or_membership_refused(ctx):
    store, config, _, _, path = ctx
    attach(store, config)
    corrupt(path, 'UPDATE campaign_candidates SET campaign_id = ?', ('other',))
    with pytest.raises(ValueError):
        library.list_config_candidate_links(store, config)
    corrupt(path, 'UPDATE campaign_candidates SET campaign_id = ?', ('c',))
    corrupt(path, 'UPDATE campaign_strategy_versions SET yaml_bytes = ?', (b'bad',))
    with pytest.raises(ValueError):
        library.list_config_candidate_links(store, config)


def test_failed_insert_rolls_back_and_recovers(ctx):
    store, config, _, _, path = ctx
    corrupt(path, "CREATE TRIGGER link_failure AFTER INSERT ON campaign_strategy_links BEGIN SELECT RAISE(ABORT, 'failure'); END")
    before = bytes_of(path)
    with pytest.raises(sqlite3.IntegrityError, match='failure'):
        attach(store, config)
    assert bytes_of(path) == before
    assert library.list_config_candidate_links(store, config) == []
    corrupt(path, 'DROP TRIGGER link_failure')
    assert attach(store, config)['status'] == 'REQUESTED_UNVERIFIED'


def test_begin_failure_preserves_caller_transaction(ctx):
    store, config, _, _, path = ctx
    store._conn.execute('BEGIN')
    store._conn.execute("UPDATE campaigns SET status = 'pending' WHERE campaign_id = 'c'")
    with pytest.raises(sqlite3.OperationalError):
        attach(store, config)
    store._conn.execute('COMMIT')
    assert store.get_campaign_full('c')['status'] == 'pending'
    assert attach(store, config)['candidate_id'] == 'd'


def test_contended_idempotence(ctx):
    store, config, _, _, path = ctx
    barrier = threading.Barrier(2)
    def run():
        with CampaignStore(str(path), busy_timeout_ms=3000) as other:
            barrier.wait(timeout=5)
            return attach(other, config)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run) for _ in range(2)]
        results = [f.result(timeout=10) for f in futures]
    assert results[0] == results[1]
    assert library.list_config_candidate_links(store, config) == [results[0]]


@pytest.mark.parametrize('field,value', [('params_json', None), ('params_json', '[]'),
                                           ('yaml_sha256', ''), ('yaml_sha256', 'other')])
def test_hash_or_parameter_corruption_refused_at_attach(ctx, field, value):
    store, config, version, _, path = ctx
    corrupt(path, 'UPDATE campaign_candidates SET yaml_sha256 = ?, params_json = ?',
            (version, '{"period": 5}'))
    corrupt(path, f'UPDATE campaign_candidates SET {field} = ?', (value,))
    before = bytes_of(path)
    with pytest.raises(ValueError):
        attach(store, config)
    assert bytes_of(path) == before
    assert library.list_config_candidate_links(store, config) == []


def test_config_corruption_fails_closed(ctx):
    store, config, _, _, path = ctx
    attach(store, config)
    corrupt(path, 'UPDATE campaign_strategy_configs SET brief_json = ?', ('{}',))
    for operation in (lambda: library.get_config_candidate_link(store, config, 'd'),
                      lambda: library.list_config_candidate_links(store, config)):
        with pytest.raises(ValueError):
            operation()


def test_existing_other_campaign_crosslink_rejected(ctx):
    store, config, _, brief, path = ctx
    store.create_campaign(campaign_id='other', candidate_id='other-candidate', created_at_ms=2,
                          symbol=brief.symbol, brief_json=brief.to_json(),
                          is_from=brief.is_from, is_to=brief.is_to,
                          oos_from=brief.oos_from, oos_to=brief.oos_to)
    before = (bytes_of(path), dict(store.get_campaign_full('other')),
              dict(store.get_candidate_full('d')))
    with pytest.raises(ValueError):
        attach(store, config, 'other', 'd')
    assert (bytes_of(path), dict(store.get_campaign_full('other')),
            dict(store.get_candidate_full('d'))) == before
    assert library.list_config_candidate_links(store, config) == []


def test_read_uses_one_snapshot_during_concurrent_drift(ctx, monkeypatch):
    store, config, _, _, path = ctx
    expected = attach(store, config)
    original = store.get_campaign_full
    changed = []
    def drift_after_read(campaign_id):
        result = original(campaign_id)
        if not changed:
            corrupt(path, "UPDATE campaigns SET symbol = 'ETHUSDT' WHERE campaign_id = 'c'")
            changed.append(True)
        return result
    monkeypatch.setattr(store, 'get_campaign_full', drift_after_read)
    assert library.list_config_candidate_links(store, config) == [expected]
    assert changed == [True]
    with pytest.raises(ValueError):
        library.list_config_candidate_links(store, config)


def test_existing_evidence_and_oos_survive_attach_and_rejection(ctx):
    store, config, version, brief, path = ctx
    corrupt(path, "UPDATE campaign_candidates SET state = 'MINTED', yaml_sha256 = ?, params_json = ? WHERE candidate_id = 'd'",
            (version, '{"period": 5}'))
    gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='SMOKE',
                                           verdict='PASS', artifact_path=None, artifact_sha256=None,
                                           details_json='{}', produced_at_ms=2)
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='MINTED',
                                      to_state='CRIBADO_PASSED', ts_ms=3, actor='owner')
    assert store.reveal_oos_window(campaign_id='c', candidate_id='d', yaml_sha256=version,
                                   ts_ms=4) == (brief.oos_from, brief.oos_to)
    store.bind_oos_verdict(campaign_id='c', candidate_id='d', verdict='PASS', gate_result_id=gate)
    def public_state():
        return (dict(store.get_campaign_full('c')), dict(store.get_candidate_full('d')),
                [dict(r) for r in store.list_transitions('d')],
                [dict(r) for r in store.list_gate_results('d')], store.get_oos_status('c'),
                store.get_strategy_version(version), library.get_strategy_config(store, config))
    before = public_state()
    assert attach(store, config)['status'] == 'YAML_HASH_MATCH'
    assert public_state() == before
    files = bytes_of(path)
    with pytest.raises(ValueError):
        attach(store, config, 'c', 'missing')
    assert bytes_of(path) == files
    assert public_state() == before
    next_gate = store.record_gate_evidence_only(campaign_id='c', candidate_id='d', gate_id='REPLAY',
                                                verdict='PASS', artifact_path=None, artifact_sha256=None,
                                                details_json='{}', produced_at_ms=5)
    store.compare_and_swap_transition(campaign_id='c', candidate_id='d', from_state='CRIBADO_PASSED',
                                      to_state='REPLAY_PASSED', ts_ms=6, actor='owner')
    assert next_gate == gate + 1
    assert [row['id'] for row in store.list_transitions('d')] == [1, 2]
    assert store.get_oos_status('c') == (True, True)


def test_legacy_schema_initializer(tmp_path):
    import asyncio
    from backend.storage.database import Database
    path = str(tmp_path / 'legacy.db')
    async def setup():
        db = Database(path)
        await db.connect()
        await db.close()
    asyncio.run(setup())
    with CampaignStore(path) as store:
        assert library.list_config_candidate_links(store, 'missing') == []


# S3/S8/S9: reach the immutable association conflict, rather than rejecting
# earlier because a different request brief does not match the campaign.
def test_same_brief_different_version_reaches_association_conflict(ctx):
    store, config, version, brief, path = ctx
    original = attach(store, config)
    data = b"name: alternative\nparameters: {period: 5}\n"
    alternative_version = library.import_strategy_version(
        store, "test", data, hashlib.sha256(data).hexdigest()
    )
    alternative_config = library.register_strategy_config(
        store, alternative_version, brief
    )
    before = bytes_of(path)
    state = (
        dict(store.get_campaign_full("c")),
        dict(store.get_candidate_full("d")),
        store.get_strategy_version(version),
        library.list_strategy_configs(store),
    )

    with pytest.raises(ValueError) as error:
        attach(store, alternative_config)

    assert str(error.value) == "candidate already associated with another request"
    assert bytes_of(path) == before
    assert library.get_config_candidate_link(store, config, "d") == original
    assert library.list_config_candidate_links(store, alternative_config) == []
    assert (
        dict(store.get_campaign_full("c")),
        dict(store.get_candidate_full("d")),
        store.get_strategy_version(version),
        library.list_strategy_configs(store),
    ) == state


# S3/S8: the first read sees one coherent snapshot; the next read detects
# committed drift. The seam is a public accessor, not a private SQL assertion.
@pytest.mark.parametrize("single", [False, True])
def test_version_accessor_race_keeps_one_link_snapshot(ctx, monkeypatch, single):
    store, config, _, _, path = ctx
    expected = attach(store, config)
    original = store.get_strategy_version
    fired = []

    def version_then_drift(version_id):
        result = original(version_id)
        if not fired:
            fired.append(True)
            with sqlite3.connect(str(path)) as writer:
                writer.execute(
                    "UPDATE campaigns SET symbol = 'ETHUSDT' "
                    "WHERE campaign_id = 'c'"
                )
                writer.execute(
                    "UPDATE campaign_candidates SET yaml_sha256 = 'wrong' "
                    "WHERE candidate_id = 'd'"
                )
        return result

    monkeypatch.setattr(store, "get_strategy_version", version_then_drift)
    operation = (
        (lambda: library.get_config_candidate_link(store, config, "d"))
        if single else
        (lambda: library.list_config_candidate_links(store, config))
    )
    assert operation() == (expected if single else [expected])
    assert fired == [True]

    monkeypatch.setattr(store, "get_strategy_version", original)
    before = bytes_of(path)
    with pytest.raises(ValueError) as error:
        operation()
    assert str(error.value) == "invalid strategy link"
    assert bytes_of(path) == before
