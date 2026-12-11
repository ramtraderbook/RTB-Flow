"""Memory authority characterization and opt-in tier contracts."""
import pytest
import yaml

from backend.generator.memory.reader import MemoryReader
from backend.generator.memory.analyzer import MemoryAnalyzer
from backend.generator.memory.writer import MemoryEntry, MemoryWriter


def entry(name, pf, result_class=None):
    return {'strategy_name': name, 'direction': 'LONG', 'pattern': name,
            'primary_trigger': 'delta_' + name, 'archetype': 'momentum',
            'validated_at': '2026-01-01', 'geometry': {'sl_pct': 1, 'max_hold_seconds': 60},
            'validation': {'pf': pf, 'win_rate': 50, 'total_trades': 30,
                           'period_from': '2026-01-01', 'period_to': '2026-01-10',
                           'backtest_mode': 'precise',
                           **({'replay_receipt_ref': 'test-receipt'} if result_class == 'VALIDATED' else {})},
            **({'result_class': result_class} if result_class else {})}


def write_entries(path, entries):
    path.write_text(yaml.safe_dump({'version': 1, 'entries': entries}), encoding='utf-8')


def test_legacy_reader_ranks_pf_and_renders_authority(tmp_path):
    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('screen', 3, 'SCREENING'), entry('unknown', 2), entry('replay', 1.5, 'VALIDATED')])
    reader = MemoryReader(path)
    entries = reader.recent_winners()
    assert [e['strategy_name'] for e in entries] == ['screen', 'unknown', 'replay']
    text = reader.render_for_prompt(entries)
    assert '[SCREENING]' in text and '[UNKNOWN]' in text and '[VALIDATED]' in text
    assert 'PF=3.00' in text and 'PF=2.00' in text and 'PF=1.50' in text


def test_legacy_analyzer_averages_all_winners(tmp_path):
    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('screen', 3, 'SCREENING'), entry('unknown', 2), entry('replay', 1, 'VALIDATED')])
    analyzer = MemoryAnalyzer(path, tmp_path / 'near.yaml')
    lessons = analyzer.compute_lessons()
    assert lessons['archetypes'][0]['avg_pf'] == 2
    assert 'edge validado' in analyzer.render_for_prompt(lessons)


def test_legacy_writer_entry_shape(tmp_path):
    path = tmp_path / 'winners.yaml'
    writer = MemoryWriter(path)
    writer.append(MemoryEntry(id='x', strategy_name='x', direction='LONG', pattern='p',
        primary_trigger='delta', geometry={'sl_pct': 1, 'max_hold_seconds': 60},
        validation={'pf': 2, 'win_rate': 50, 'total_trades': 30, 'period_from': 'a',
                    'period_to': 'b', 'backtest_mode': 'precise'},
        validated_at='2026-01-01', run_id='r', full_yaml='direction: LONG', result_class='SCREENING'))
    item = yaml.safe_load(path.read_text(encoding='utf-8'))['entries'][0]
    assert item['result_class'] == 'SCREENING' and item['validated_at'] == '2026-01-01'
    assert item['validation']['pf'] == 2 and 'origin' not in item


def test_exploration_tier_not_financially_ranked_or_rendered(tmp_path):
    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('zeta', 99, 'SCREENING'), entry('alpha', 0.1),
                         entry('replay', 7, 'VALIDATED'), entry('campaign', 8, 'CAMPAIGN_EVIDENCE')])
    reader = MemoryReader(path)
    entries = reader.recent_winners(evidence_tier='EXPLORATION')
    assert [e['strategy_name'] for e in entries] == ['alpha', 'zeta']
    rendered = reader.render_for_prompt(entries, evidence_tier='EXPLORATION')
    assert 'pistas exploratorias' in rendered.lower()
    assert 'PF=' not in rendered and '99' not in rendered and '0.1' not in rendered
    assert 'replay' not in rendered and 'campaign' not in rendered


def test_replay_tier_only_validated_and_campaign_never_injected(tmp_path):
    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('screen', 9, 'SCREENING'), entry('unknown', 8),
                         entry('replay', 2, 'VALIDATED'), entry('campaign', 7, 'CAMPAIGN_EVIDENCE')])
    reader = MemoryReader(path)
    entries = reader.recent_winners(evidence_tier='REPLAY_CONFIRMED')
    assert [e['strategy_name'] for e in entries] == ['replay']
    text = reader.render_for_prompt(entries, evidence_tier='REPLAY_CONFIRMED')
    assert 'Replay' in text and 'PF=2.00' in text and 'robusta' not in text
    assert reader.recent_winners(evidence_tier='CAMPAIGN_EVIDENCE') == []


def test_tiered_analyzer_excludes_unvalidated_financials_but_keeps_semantics(tmp_path):
    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('screen', 99, 'SCREENING'), entry('unknown', 70),
                         entry('replay', 2, 'VALIDATED'), entry('replay2', 4, 'VALIDATED')])
    analyzer = MemoryAnalyzer(path, tmp_path / 'near.yaml')
    lessons = analyzer.compute_lessons(evidence_tiers=True)
    assert lessons['archetypes'][0]['winner_count'] == 4
    assert lessons['archetypes'][0]['avg_pf'] == 3
    text = analyzer.render_for_prompt(lessons)
    assert '99' not in text and '70' not in text and 'edge validado' not in text.lower()
    assert 'delta' in text


def test_tiered_writer_adds_origin_without_reclassifying_previous_entries(tmp_path):
    path = tmp_path / 'winners.yaml'
    old = entry('old', 2)
    write_entries(path, [old])
    writer = MemoryWriter(path, evidence_tiers=True)
    writer.append(MemoryEntry(id='new', strategy_name='new', direction='LONG', pattern='p',
        primary_trigger='delta', geometry={'sl_pct': 1, 'max_hold_seconds': 60},
        validation={'pf': 2, 'win_rate': 50, 'total_trades': 30, 'period_from': 'a',
                    'period_to': 'b', 'backtest_mode': 'precise'},
        validated_at='2026-01-01', run_id='r', full_yaml='direction: LONG', result_class='SCREENING'))
    items = yaml.safe_load(path.read_text(encoding='utf-8'))['entries']
    assert items[0] == old
    assert items[1]['origin'] == 'generator_llm' and items[1]['result_class'] == 'SCREENING'
    assert items[1]['validated_at'] == '2026-01-01'


@pytest.mark.parametrize(('mode', 'exploration', 'lessons'), [
    ('off', False, False), ('winners', True, False),
    ('lessons', False, True), ('both', True, True),
])
def test_prompt_builder_tier_modes_use_isolated_memory(tmp_path, monkeypatch, mode, exploration, lessons):
    from backend.generator.features import GeneratorFeatures
    from backend.generator.llm_designer.models import DesignerConfig
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    from backend.generator.models import LLMRunConfig
    import backend.generator.memory as memory

    path = tmp_path / 'winners.yaml'
    write_entries(path, [entry('screen', 99, 'SCREENING'), entry('unknown', 70),
                         entry('replay', 2, 'VALIDATED'), entry('campaign', 88, 'CAMPAIGN_EVIDENCE')])
    monkeypatch.setattr(memory, 'MemoryReader', lambda: MemoryReader(path))
    monkeypatch.setattr(memory, 'MemoryAnalyzer', lambda: MemoryAnalyzer(path, tmp_path / 'near.yaml'))
    run = LLMRunConfig(run_id='run', strategy_brief='test', direction='LONG', memory_mode=mode,
                       catalog_snapshot={'allowed_catalog': {'general': []}})
    cfg = DesignerConfig(features=GeneratorFeatures(memory_evidence_tiers_v1=True))
    builder = PromptBuilder(run, cfg)
    builder._current_archetype = 'momentum'
    text = builder._build_memory_section()
    assert ('## Pistas exploratorias\n' in text) == exploration
    assert ('## Pistas exploratorias y lecciones semánticas' in text) == lessons
    assert 'campaign' not in text and 'PF=99' not in text and 'PF=70' not in text
    if exploration:
        assert 'Candidatas de Replay' in text and 'PF=2.00' in text


@pytest.mark.parametrize('mode', ['winners', 'lessons', 'both'])
def test_holdout_run_never_injects_unbounded_memory(mode):
    from backend.generator.llm_designer.models import DesignerConfig
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    from backend.generator.models import LLMRunConfig

    run = LLMRunConfig(run_id='run', strategy_brief='test', memory_mode=mode,
                       holdout_window={'date_from': '2026-10-06', 'date_to': '2026-10-12'},
                       catalog_snapshot={'allowed_catalog': {'general': []}})
    assert PromptBuilder(run, DesignerConfig())._build_memory_section() == ''


def test_tiered_nearmiss_writer_records_authority(tmp_path):
    from backend.generator.memory.writer import NearMissEntry, NearMissWriter
    path = tmp_path / 'near.yaml'
    writer = NearMissWriter(path, evidence_tiers=True, result_class='SCREENING')
    writer.append(NearMissEntry(id='nm', strategy_name='nm', direction='LONG', pattern='p',
        primary_trigger='delta', outcome='FAIL_FITNESS', failures=['no signals'], rejection_layer='fitness',
        fitness_score=0, metrics={}, geometry={}, saved_at='2026-01-01', run_id='r', backtest_mode='precise'))
    saved = yaml.safe_load(path.read_text(encoding='utf-8'))['entries'][0]
    assert (saved['origin'], saved['result_class'], saved['saved_at']) == ('generator_llm', 'SCREENING', '2026-01-01')


def test_exploration_sorted_by_date_then_name_and_limited(tmp_path):
    path = tmp_path / 'winners.yaml'
    a, b, c = entry('alpha', 2, 'SCREENING'), entry('beta', 2, 'SCREENING'), entry('zeta', 2, 'SCREENING')
    a['validated_at'] = '2025-01-01T00:00:00Z'
    b['validated_at'] = c['validated_at'] = '2026-01-01T00:00:00Z'
    write_entries(path, [a, c, b])
    selected = MemoryReader(path).recent_winners(evidence_tier='EXPLORATION', top_n=2)
    assert [x['strategy_name'] for x in selected] == ['beta', 'zeta']


def test_unbound_validated_is_unknown_and_not_replay(tmp_path):
    path = tmp_path / 'winners.yaml'
    unbound, bound = entry('unbound', 2, 'VALIDATED'), entry('bound', 3, 'VALIDATED')
    del unbound['validation']['replay_receipt_ref']
    bound['validation']['replay_receipt_ref'] = 'receipt-123'
    write_entries(path, [unbound, bound])
    reader = MemoryReader(path)
    replay = reader.recent_winners(evidence_tier='REPLAY_CONFIRMED')
    explore = reader.recent_winners(evidence_tier='EXPLORATION')
    assert [e['strategy_name'] for e in replay] == ['bound']
    assert [e['strategy_name'] for e in explore] == ['unbound']
    assert '[UNKNOWN]' in reader.render_for_prompt(explore, evidence_tier='EXPLORATION')
    assert 'unbound' not in reader.render_for_prompt([unbound], evidence_tier='REPLAY_CONFIRMED')


@pytest.mark.parametrize('bad', [None, 'bad', '1.5'])
def test_tiered_analyzer_ignores_invalid_pf(tmp_path, bad):
    path = tmp_path / 'winners.yaml'
    a, b = entry('a', bad, 'VALIDATED'), entry('b', 2, 'VALIDATED')
    a['validation']['replay_receipt_ref'] = b['validation']['replay_receipt_ref'] = 'receipt'
    write_entries(path, [a, b])
    lessons = MemoryAnalyzer(path, tmp_path / 'near.yaml').compute_lessons(evidence_tiers=True)
    assert lessons['archetypes'][0]['avg_pf'] == 2
