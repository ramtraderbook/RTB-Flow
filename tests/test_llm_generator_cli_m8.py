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
