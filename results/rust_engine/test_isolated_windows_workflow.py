"""Static safety contract; this does not execute the hosted workflow."""
from pathlib import Path
import hashlib
import importlib.util
import io
import shlex
import shutil
import subprocess
import sys
import tempfile
import zipfile

import pandas as pd
import pytest
import yaml


WORKFLOW = Path('.github/workflows/rust-engine-isolated-windows.yml')


def test_manual_disposable_runner_and_pinned_actions():
    doc = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    assert set(doc['on']) == {'workflow_dispatch'}
    assert doc['permissions'] == {'contents': 'read'}
    job = doc['jobs']['full-suite']
    assert job['runs-on'] == 'windows-2022'
    steps = job['steps']
    actions = [step['uses'] for step in steps if 'uses' in step]
    assert actions == [
        'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
        'actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065',
    ]
    assert steps[0]['with']['persist-credentials'] == 'false'
    assert steps[1]['with'] == {'python-version': '3.14', 'architecture': 'x64'}


def test_identity_dependencies_and_unfiltered_suite_are_recorded():
    text = WORKFLOW.read_text(encoding='utf-8')
    for required in (
        'requirements-nautilus.txt', 'requirements.txt', 'pip freeze --all',
        'pip check', 'git rev-parse HEAD', 'GITHUB_SHA', 'platform.platform()',
        'sys.version', 'nautilus_trader.__version__', 'engine_native.load_native()',
        'module.__file__', 'PINNED_SHA256', 'sha256', 'RTB_WFO_REAL_SMOKE',
        'RTB_FLOW_FORCE_CI_FIXTURE_DATA', '-m pytest backend_nautilus/tests -o addopts=',
        'Tee-Object', '$LASTEXITCODE', 'pytest exit code', '-rs',
    ):
        assert required in text, required
    assert '--deselect' not in text
    assert 'continue-on-error' not in text
    assert 'upload-artifact' not in text


def test_wfo_staging_and_async_plugin_contract():
    doc = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    job = doc['jobs']['full-suite']
    assert job['env']['RTB_WFO_REAL_SMOKE'] == '1'
    assert 'FORCE_CI_FIXTURE_DATA' not in job['env']
    text = WORKFLOW.read_text(encoding='utf-8')
    assert 'pytest-asyncio' in text
    assert 'pytest_asyncio.plugin' in text
    assert 'stage_windows_wfo_inputs.py' in text
    assert text.index('stage_windows_wfo_inputs.py') < text.index('-m pytest backend_nautilus/tests')


def test_public_pr_gate_precedes_wfo_and_rejects_stale_or_missing_summary():
    doc = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    steps = doc['jobs']['full-suite']['steps']
    gate_index = next(i for i, step in enumerate(steps)
                      if 'scripts/run_fidelity_gates.py --gate-scope pr' in step.get('run', ''))
    gate = steps[gate_index]['run']
    stage_index = next(i for i, step in enumerate(steps)
                       if 'stage_windows_wfo_inputs.py' in step.get('run', ''))
    suite_index = next(i for i, step in enumerate(steps)
                       if '-m pytest backend_nautilus/tests' in step.get('run', ''))
    assert gate_index < stage_index < suite_index
    assert "if (Test-Path 'fidelity_gates_summary.json')" in gate
    assert gate.index("if (Test-Path 'fidelity_gates_summary.json')") < gate.index('scripts/run_fidelity_gates.py')
    assert 'python -B scripts/run_fidelity_gates.py --gate-scope pr' in gate
    assert 'Tee-Object' in gate and 'fidelity-pr.log' in gate
    assert '$code = $LASTEXITCODE' in gate and 'if ($code -ne 0) { exit $code }' in gate
    assert "if (-not (Test-Path 'fidelity_gates_summary.json'))" in gate
    assert "ConvertFrom-Json" in gate
    assert "$summary.gate_status -ne 'passed'" in gate
    assert "$summary.gate_scope -ne 'pr'" in gate


@pytest.fixture
def private_pytest():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


def test_async_plugin_loads_once_and_runs_async_test(tmp_path, private_pytest):
    workflow = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    script = workflow['jobs']['full-suite']['steps'][-1]['run']
    line = next(line for line in script.splitlines() if 'python -B -m pytest ' in line)
    tokens = shlex.split(line.split(' 2>&1')[0])
    args = []
    for index, token in enumerate(tokens):
        if token == '-p':
            args += ['-p', tokens[index + 1]]
    assert args == ['-p', 'no:asyncio', '-p', 'pytest_asyncio.plugin']
    (tmp_path / 'test_async.py').write_text(
        'import pytest\n'
        '@pytest.mark.asyncio\n'
        'async def test_real_async():\n'
        '    assert True\n', encoding='utf-8')
    (tmp_path / 'conftest.py').write_text(
        'def pytest_configure(config):\n'
        '    matches = [p for p in config.pluginmanager.get_plugins() '
        'if getattr(p, "__name__", "") == "pytest_asyncio.plugin"]\n'
        '    assert len(matches) == 1\n', encoding='utf-8')
    result = subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-p',
                             'no:cacheprovider', *args, str(tmp_path / 'test_async.py')],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '1 passed' in result.stdout

    # Only pytest and its runtime dependencies are available to the isolated
    # interpreter: neither site-packages nor the fixture directory is on sys.path.
    private = private_pytest
    for name in ('pytest', '_pytest', 'pluggy', 'packaging', 'pygments', 'iniconfig', 'colorama'):
        spec = importlib.util.find_spec(name)
        if spec is None and name == 'colorama':
            continue  # optional Windows terminal dependency
        assert spec is not None, f'missing pytest dependency: {name}'
        source = Path(spec.origin).parent
        shutil.copytree(source, private / name, ignore=shutil.ignore_patterns('__pycache__'))
    py_spec = importlib.util.find_spec('py')
    assert py_spec is not None
    shutil.copyfile(py_spec.origin, private / 'py.py')
    launcher = (
        'import importlib.util, sys\n'
        f'sys.path.insert(0, {str(private)!r})\n'
        'assert importlib.util.find_spec("pytest_asyncio") is None\n'
        'import pytest\n'
        'print("ISOLATED_PYTEST_ORIGIN=" + pytest.__file__, flush=True)\n'
        'print("ASYNCIO_SPEC_ABSENT", flush=True)\n'
        f'raise SystemExit(pytest.main({args!r} + ["--collect-only", "test_async.py"]))\n'
    )
    missing = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', launcher], cwd=tmp_path,
                             capture_output=True, text=True)
    output = missing.stdout + missing.stderr
    assert 'ASYNCIO_SPEC_ABSENT' in missing.stdout, output
    assert str(private) in missing.stdout, output
    assert missing.returncode != 0, output
    assert 'Error importing plugin "pytest_asyncio.plugin"' in output, output
    assert "No module named 'pytest_asyncio'" in output, output
    assert 'test session starts' not in output, output


def _stager():
    path = Path('results/rust_engine/stage_windows_wfo_inputs.py')
    spec = importlib.util.spec_from_file_location('wfo_stage', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _archive(timestamp):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('BTCUSDT-aggTrades-2026-03-01.csv',
                         'agg_trade_id,price,quantity,first_trade_id,last_trade_id,transact_time,is_buyer_maker\n'
                         f'1,100.0,0.5,1,1,{timestamp},false\n')
    return buf.getvalue()


def test_verified_archive_uses_canonical_parquet_contract(tmp_path):
    stager = _stager()
    data = _archive(1772323200000)
    digest = hashlib.sha256(data).hexdigest()
    stager.stage_day('2026-03-01', data, digest, tmp_path)
    df = pd.read_parquet(tmp_path / 'btcusdt/aggTrades/2026-03-01.parquet')
    assert len(df) == 1
    assert df['timestamp'].tolist() == [1772323200000]
    assert df['price'].tolist() == [100.0]
    assert df['quantity'].tolist() == [0.5]
    assert df['is_buyer_maker'].tolist() == [False]


def test_rejects_bad_checksum_and_wrong_day(tmp_path):
    stager = _stager()
    data = _archive(1772409600000)
    with pytest.raises(ValueError, match='checksum'):
        stager.stage_day('2026-03-01', data, '0' * 64, tmp_path)
    assert not (tmp_path / 'btcusdt/aggTrades/2026-03-01.parquet').exists()
    with pytest.raises(ValueError, match='timestamp'):
        stager.stage_day('2026-03-01', data, hashlib.sha256(data).hexdigest(), tmp_path)
