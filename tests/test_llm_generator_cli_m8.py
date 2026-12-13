import asyncio
import argparse
import json

from scripts import llm_generator as cli


def test_top_level_help_marks_submit_retired(capsys):
    import pytest
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(['--help'])
    out = capsys.readouterr()
    assert exc.value.code == 0
    assert 'submit (retirado' in out.out
    assert out.err == ''


def test_preflight_invalid_config(tmp_path, capsys):
    config = tmp_path / 'config.json'
    config.write_text('{}', encoding='utf-8')
    args = cli.build_parser().parse_args(['preflight', '--config', str(config)])
    assert asyncio.run(cli.cmd_preflight(args)) == 1
    out = capsys.readouterr()
    report = json.loads(out.out)
    assert report['preflight_version'] == 1
    assert report['ok'] is False
    assert report['errors']
    assert out.err == ''


def test_export_hash_mismatch_writes_nothing(tmp_path, monkeypatch, capsys):
    class Response:
        status_code = 200
        content = b'yaml'
        def raise_for_status(self):
            pass
        def json(self):
            return {'yaml_raw_sha256': 'wrong'}
    monkeypatch.setattr(cli.requests, 'get', lambda *a, **kw: Response())
    args = argparse.Namespace(strategy_id=1, api='http://example', output=str(tmp_path))
    assert asyncio.run(cli.cmd_export(args)) == 1
    out = capsys.readouterr()
    assert out.out == ''
    assert out.err == 'ERROR: YAML SHA-256 mismatch\n'
    assert list(tmp_path.iterdir()) == []


class _Resp:
    def __init__(self, status=200, content=b'', payload=None):
        self.status_code = status
        self.content = content
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


def _export_args(tmp_path, out='out'):
    return argparse.Namespace(strategy_id=7, api='http://example', output=str(tmp_path / out))


def _fake_get(yaml_bytes, manifest_status=200, manifest=None):
    import hashlib
    if manifest is None:
        manifest = {'yaml_raw_sha256': hashlib.sha256(yaml_bytes).hexdigest(), 'yaml_binding': 'VERIFIED',
                    'fresh_replay': {'result_class': 'VALIDATED', 'approval': 'APPROVED'}}

    def get(url, **kwargs):
        if url.endswith('/yaml'):
            return _Resp(content=yaml_bytes)
        return _Resp(status=manifest_status, content=json.dumps(manifest).encode(), payload=manifest)
    return get


def test_export_success_writes_exact_bytes(tmp_path, monkeypatch, capsys):
    yaml_bytes = b'name: x\r\nenabled: true\r\n'
    monkeypatch.setattr(cli.requests, 'get', _fake_get(yaml_bytes))
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path))) == 0
    out = capsys.readouterr()
    target = tmp_path / 'out' / 'strategy_7.yaml'
    assert target.read_bytes() == yaml_bytes
    assert json.loads((tmp_path / 'out' / 'strategy_7.manifest.json').read_text())['yaml_raw_sha256']
    assert out.out.splitlines() == [str(target.resolve()), str((tmp_path / 'out' / 'strategy_7.manifest.json').resolve())]
    assert out.err == ''
    assert sorted(p.name for p in (tmp_path / 'out').iterdir()) == ['strategy_7.manifest.json', 'strategy_7.yaml']


def test_export_manifest_404_and_409_write_nothing(tmp_path, monkeypatch, capsys):
    for status, message in ((404, 'ERROR: Research manifest unavailable (404; feature may be disabled)\n'),
                            (409, 'ERROR: Research manifest binding mismatch (409)\n')):
        monkeypatch.setattr(cli.requests, 'get', _fake_get(b'name: x\n', manifest_status=status))
        assert asyncio.run(cli.cmd_export(_export_args(tmp_path, f'o{status}'))) == 1
        out = capsys.readouterr()
        assert (out.out, out.err) == ('', message)
        assert not (tmp_path / f'o{status}').exists()


def test_export_refuses_data_dir_and_existing_files(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    monkeypatch.setattr(cli.requests, 'get', _fake_get(b'name: x\n'))
    data_dir = Path(cli.__file__).resolve().parent.parent / 'data' / 'exports'
    args = argparse.Namespace(strategy_id=7, api='http://example', output=str(data_dir))
    assert asyncio.run(cli.cmd_export(args)) == 1
    assert capsys.readouterr().err == 'ERROR: Output under data/ is forbidden\n'
    existing = tmp_path / 'out'
    existing.mkdir()
    (existing / 'strategy_7.yaml').write_bytes(b'keep')
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path))) == 1
    assert capsys.readouterr().err == 'ERROR: Output file already exists\n'
    assert (existing / 'strategy_7.yaml').read_bytes() == b'keep'
    assert sorted(p.name for p in existing.iterdir()) == ['strategy_7.yaml']


def test_export_failure_mid_publish_leaves_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.requests, 'get', _fake_get(b'name: x\n'))
    real_link = cli.os.link
    calls = []

    def flaky_link(src, dst):
        calls.append(dst)
        if len(calls) == 2:
            raise OSError('disk full')
        return real_link(src, dst)

    monkeypatch.setattr(cli.os, 'link', flaky_link)
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path))) == 2
    assert capsys.readouterr().err == 'ERROR: disk full\n'
    assert list((tmp_path / 'out').iterdir()) == []


def test_preflight_ok_and_bad_file(tmp_path, capsys):
    from backend.generator.launch_config import normalize_launch_payload
    payload = {'strategy_brief': 'Scalp order flow', 'run_config': {'indicator_filters': {'modules': ['general', 'orderflow']}, 'date_from': '2026-01-01', 'date_to': '2026-01-31'}}
    _, errors = normalize_launch_payload(payload)
    config = tmp_path / 'ok.json'
    config.write_text(json.dumps(payload), encoding='utf-8')
    code = asyncio.run(cli.cmd_preflight(cli.build_parser().parse_args(['preflight', '--config', str(config)])))
    report = json.loads(capsys.readouterr().out)
    # Paridad: el CLI acepta/rechaza exactamente lo mismo que el normalizador de la API.
    assert errors == [] and code == 0 and report['ok'] is True and report['errors'] == []
    missing = tmp_path / 'missing.json'
    assert asyncio.run(cli.cmd_preflight(cli.build_parser().parse_args(['preflight', '--config', str(missing)]))) == 2
    out = capsys.readouterr()
    assert out.out == '' and out.err.startswith('ERROR: ')


def test_launch_refuses_invalid_and_posts_valid(tmp_path, monkeypatch, capsys):
    from backend.generator.launch_config import normalize_launch_payload
    bad = tmp_path / 'bad.json'
    bad.write_text('{}', encoding='utf-8')
    posted = []
    monkeypatch.setattr(cli.requests, 'post', lambda url, **kw: posted.append((url, kw['json'])) or _Resp(payload={'run_id': 'llm_abc'}))
    assert asyncio.run(cli.cmd_launch(cli.build_parser().parse_args(['launch', '--config', str(bad), '--api', 'http://example']))) == 1
    assert json.loads(capsys.readouterr().out)['ok'] is False
    assert posted == []
    payload = {'strategy_brief': 'Scalp order flow', 'run_config': {'indicator_filters': {'modules': ['general', 'orderflow']}, 'date_from': '2026-01-01', 'date_to': '2026-01-31'}}
    assert normalize_launch_payload(payload)[1] == []
    good = tmp_path / 'good.json'
    good.write_text(json.dumps(payload), encoding='utf-8')
    assert asyncio.run(cli.cmd_launch(cli.build_parser().parse_args(['launch', '--config', str(good), '--api', 'http://example/']))) == 0
    assert capsys.readouterr().out == 'llm_abc\n'
    defaulted = {**payload, 'generator_features': {'system_prompt_v2_v1': True}}
    assert posted == [('http://example/api/generator/llm/milestones', defaulted)]
    assert asyncio.run(cli.cmd_launch(cli.build_parser().parse_args(['launch', '--mode', 'classic', '--config', str(good), '--api', 'http://example']))) == 0
    assert capsys.readouterr().out == 'llm_abc\n'
    assert posted[-1] == ('http://example/api/generator/llm/runs', defaulted)
    explicit = {**payload, 'generator_features': {'system_prompt_v2_v1': False}}
    good.write_text(json.dumps(explicit), encoding='utf-8')
    assert asyncio.run(cli.cmd_launch(cli.build_parser().parse_args(['launch', '--config', str(good), '--api', 'http://example']))) == 0
    assert capsys.readouterr().out == 'llm_abc\n'
    assert posted[-1] == ('http://example/api/generator/llm/milestones', explicit)


def test_preflight_mode_rejects_classic_features(tmp_path, capsys):
    payload = {'strategy_brief': 'Scalp', 'run_config': {'indicator_filters': {'modules': ['orderflow']}}, 'generator_features': {'exploration_progress_v1': True}}
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(payload), encoding='utf-8')
    for mode, expected in [('milestone', 1), ('classic', 0)]:
        args = cli.build_parser().parse_args(['preflight', '--mode', mode, '--config', str(config)])
        assert asyncio.run(cli.cmd_preflight(args)) == expected
        assert json.loads(capsys.readouterr().out)['ok'] == (expected == 0)


def _manifest(yaml_bytes, **overrides):
    import hashlib
    base = {'yaml_raw_sha256': hashlib.sha256(yaml_bytes).hexdigest(), 'yaml_binding': 'VERIFIED',
            'fresh_replay': {'result_class': 'VALIDATED', 'approval': 'APPROVED'}}
    base.update(overrides)
    return base


def test_export_requires_fresh_replay_approval(tmp_path, monkeypatch, capsys):
    yaml_bytes = b'name: x\n'
    manifest = _manifest(yaml_bytes, fresh_replay={'result_class': 'UNKNOWN', 'approval': 'MISSING'}, yaml_binding='UNVERIFIED')
    monkeypatch.setattr(cli.requests, 'get', _fake_get(yaml_bytes, manifest=manifest))
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path))) == 1
    out = capsys.readouterr()
    assert (out.out, out.err) == ('', 'ERROR: Export requires a fresh Replay approval (approval=MISSING)\n')
    assert not (tmp_path / 'out').exists()


def test_export_unverified_binding_warns_but_exports(tmp_path, monkeypatch, capsys):
    yaml_bytes = b'name: x\n'
    monkeypatch.setattr(cli.requests, 'get', _fake_get(yaml_bytes, manifest=_manifest(yaml_bytes, yaml_binding='UNVERIFIED')))
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path))) == 0
    out = capsys.readouterr()
    assert out.err == 'WARNING: Replay approval is not bound to these YAML bytes (yaml_binding=UNVERIFIED)\n'
    assert (tmp_path / 'out' / 'strategy_7.yaml').read_bytes() == yaml_bytes


def test_export_non_object_manifest_and_yaml_404(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.requests, 'get', lambda url, **kw: _Resp(content=b'name: x\n') if url.endswith('/yaml') else _Resp(content=b'[1]', payload=[1]))
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path, 'a'))) == 2
    assert capsys.readouterr().err == 'ERROR: API response is not a JSON object\n'
    monkeypatch.setattr(cli.requests, 'get', lambda url, **kw: _Resp(status=404, payload={'detail': 'Estrategia 7 no encontrada'}))
    assert asyncio.run(cli.cmd_export(_export_args(tmp_path, 'b'))) == 1
    assert capsys.readouterr().err == 'ERROR: HTTP 404: Estrategia 7 no encontrada\n'
    assert not (tmp_path / 'a').exists() and not (tmp_path / 'b').exists()


def test_export_refuses_repo_code_dirs_and_file_output(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    monkeypatch.setattr(cli.requests, 'get', _fake_get(b'name: x\n'))
    strategies = Path(cli.__file__).resolve().parent.parent / 'backend' / 'signals' / 'strategies'
    args = argparse.Namespace(strategy_id=7, api='http://example', output=str(strategies))
    assert asyncio.run(cli.cmd_export(args)) == 1
    assert capsys.readouterr().err == 'ERROR: Output under data/ is forbidden\n'
    as_file = tmp_path / 'file'
    as_file.write_text('x')
    args = argparse.Namespace(strategy_id=7, api='http://example', output=str(as_file))
    assert asyncio.run(cli.cmd_export(args)) == 1
    assert capsys.readouterr().err == 'ERROR: Output path is not a directory\n'


def test_preflight_cli_sends_lane_for_classic_and_preserves_milestone(tmp_path, monkeypatch, capsys):
    import pytest
    import sys
    payload = {'strategy_brief': 'Scalp order flow', 'run_config': {'indicator_filters': {'modules': ['general', 'orderflow']}, 'date_from': '2026-01-01', 'date_to': '2026-01-31'}}
    config = tmp_path / 'config.json'
    config.write_text(json.dumps(payload), encoding='utf-8')
    calls = []
    def post(url, **kwargs):
        calls.append((url, kwargs))
        return _Resp(payload={'ready': url.endswith('?lane=classic')})
    monkeypatch.setattr(cli.requests, 'post', post)
    for mode, code, suffix in [('classic', 0, '?lane=classic'), ('milestone', 1, '')]:
        monkeypatch.setattr(sys, 'argv', ['llm_generator', 'preflight', '--config', str(config), '--api', 'http://example/', '--mode', mode])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == code
        out = capsys.readouterr()
        assert out.err == ''
        assert json.loads(out.out) == {'preflight_version': 1, 'ok': code == 0, 'errors': [], 'readiness': {'ready': code == 0}}
        assert calls[-1] == ('http://example/api/generator/llm/preflight' + suffix, {'json': payload, 'timeout': 30})


def test_preflight_api_not_ready_blocks(tmp_path, monkeypatch, capsys):
    payload = {'strategy_brief': 'Scalp order flow', 'run_config': {'indicator_filters': {'modules': ['general', 'orderflow']}, 'date_from': '2026-01-01', 'date_to': '2026-01-31'}}
    config = tmp_path / 'ok.json'
    config.write_text(json.dumps(payload), encoding='utf-8-sig')  # BOM de PowerShell aceptado
    monkeypatch.setattr(cli.requests, 'post', lambda url, **kw: _Resp(payload={'ready': False, 'cache': {'ready': False}}))
    code = asyncio.run(cli.cmd_preflight(cli.build_parser().parse_args(['preflight', '--config', str(config), '--api', 'http://example'])))
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report['ok'] is False and report['readiness']['ready'] is False


def test_launch_api_rejection_shows_detail(tmp_path, monkeypatch, capsys):
    payload = {'strategy_brief': 'Scalp order flow', 'run_config': {'indicator_filters': {'modules': ['general', 'orderflow']}, 'date_from': '2026-01-01', 'date_to': '2026-01-31'}}
    config = tmp_path / 'ok.json'
    config.write_text(json.dumps(payload), encoding='utf-8')
    monkeypatch.setattr(cli.requests, 'post', lambda url, **kw: _Resp(status=409, payload={'detail': 'run already in progress'}))
    code = asyncio.run(cli.cmd_launch(cli.build_parser().parse_args(['launch', '--config', str(config), '--api', 'http://example'])))
    out = capsys.readouterr()
    assert code == 1 and out.out == '' and out.err == 'ERROR: HTTP 409: run already in progress\n'
