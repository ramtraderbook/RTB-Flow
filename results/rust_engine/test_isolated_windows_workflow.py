"""Static safety contract; this does not execute the hosted workflow."""
from pathlib import Path
import ast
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
    assert 'RTB_FLOW_FORCE_CI_FIXTURE_DATA' not in job['env']
    gate = next(step for step in job['steps'] if step.get('name') == 'Run public PR fidelity gate in this checkout')
    assert gate['env']['RTB_FLOW_FORCE_CI_FIXTURE_DATA'] == '1'
    text = WORKFLOW.read_text(encoding='utf-8')
    for value in ('RTB_WFO_SMOKE_DATA_DIR', 'RTB_WFO_SMOKE_GATE_SHA256', '$env:TEMP', '--data-dir', 'python_executable', 'summary.cwd'):
        assert value in text
    text = WORKFLOW.read_text(encoding='utf-8')
    assert 'pytest-asyncio' in text
    assert 'pytest_asyncio.plugin' in text
    assert 'stage_windows_wfo_inputs.py' in text
    assert text.index('stage_windows_wfo_inputs.py') < text.index('-m pytest backend_nautilus/tests')


def test_fixture_scope_and_stock_depth_nodes_propagate_exit_code():
    text = WORKFLOW.read_text(encoding='utf-8')
    steps = yaml.load(text, Loader=yaml.BaseLoader)['jobs']['full-suite']['steps']
    gate = next(step for step in steps if step.get('name') == 'Run public PR fidelity gate in this checkout')
    assert text.count('RTB_FLOW_FORCE_CI_FIXTURE_DATA') == 1
    assert gate['env']['RTB_FLOW_FORCE_CI_FIXTURE_DATA'] == '1'
    scoped = next(step for step in steps if step.get('name') == 'Run scoped Rust engine evidence tests')
    script = scoped['run']
    for node in ('test_unmodified_trapped_strategy_is_disabled',
                 'test_expanded_composition_delivers_identical_depth'):
        assert script.count('results/rust_engine/test_expanded_depth_reference.py::' + node) == 1
    command = script.index('python -B -m pytest ')
    capture = script.index('$code = $LASTEXITCODE', command)
    propagate = script.index('if ($code -ne 0) { exit $code }', capture)
    assert command < capture < propagate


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


def test_oi_contract_and_unsafe_destination(tmp_path):
    stager = _stager()
    root = tmp_path / 'empty'
    root.mkdir()
    assert stager.validate_data_root(root) == root.resolve()
    with pytest.raises(ValueError):
        stager.validate_data_root(Path('relative'))
    (root / 'existing').touch()
    with pytest.raises(ValueError):
        stager.validate_data_root(root)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        rows = ['create_time,symbol,sum_open_interest,sum_open_interest_value']
        rows += [f'{t:%Y-%m-%d %H:%M:%S},BTCUSDT,123.5,1000' for t in pd.date_range('2026-03-01', periods=288, freq='5min')]
        archive.writestr('BTCUSDT-metrics-2026-03-01.csv', '\n'.join(rows))
    data = buf.getvalue()
    with pytest.raises(ValueError, match='checksum'):
        stager.stage_oi_day('2026-03-01', data, '0' * 64, tmp_path)
    assert not (tmp_path / 'btcusdt/oi_history/2026-03-01.parquet').exists()
    stager.stage_oi_day('2026-03-01', data, hashlib.sha256(data).hexdigest(), tmp_path)
    df = pd.read_parquet(tmp_path / 'btcusdt/oi_history/2026-03-01.parquet')
    assert len(df) == 288 and df.timestamp.dtype == 'int64' and df.sum_open_interest.dtype == 'float64'
    assert df.timestamp.iloc[0] == 1772323200000 and (df.sum_open_interest == 123.5).all()


def test_oi_rejects_noncanonical_utc_text(tmp_path):
    stager = _stager()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        rows = ['create_time,symbol,sum_open_interest']
        rows += [f'{t:%Y-%m-%d %H:%M:%S},BTCUSDT,123.5' for t in pd.date_range('2026-03-01', periods=288, freq='5min')]
        rows[1] = '2026-3-1 00:00:00,BTCUSDT,123.5'
        archive.writestr('BTCUSDT-metrics-2026-03-01.csv', '\n'.join(rows))
    data = buf.getvalue()
    with pytest.raises(ValueError):
        stager.stage_oi_day('2026-03-01', data, hashlib.sha256(data).hexdigest(), tmp_path)
    assert not (tmp_path / 'btcusdt/oi_history/2026-03-01.parquet').exists()


def test_scoped_evidence_is_required_independently_of_stock_suite():
    steps = yaml.load(WORKFLOW.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)['jobs']['full-suite']['steps']
    scoped = next(s for s in steps if s.get('name') == 'Run scoped Rust engine evidence tests')
    script = scoped['run']
    for name in ('test_publication_bus_wheel_contract.py', 'test_offline_paper_native_assembly.py',
                 'test_registry_write_observer.py', 'test_expanded_depth_reference.py',
                 'test_isolated_windows_workflow.py', 'test_win_scratch.py'):
        assert 'results/rust_engine/' + name in script
    assert 'rust-engine-pytest.log' in script and '$code = $LASTEXITCODE' in script
    assert 'if ($code -ne 0) { exit $code }' in script
    assert 'if' not in scoped and 'continue-on-error' not in scoped
    assert steps.index(scoped) < next(i for i, s in enumerate(steps) if s.get('name') == 'Run full Nautilus suite including slow tests')
    line = next(line for line in script.splitlines() if 'python -B -m pytest ' in line)
    selectors = [token for token in shlex.split(line.split(' 2>&1')[0]) if '::' in token]
    assert selectors
    for selector in selectors:
        path, node = selector.split('::', 1)
        assert path == 'results/rust_engine/test_expanded_depth_reference.py'
        source = subprocess.run(['git', 'show', f'HEAD:{path}'], check=True,
                                capture_output=True, text=True).stdout
        functions = {item.name for item in ast.parse(source).body
                     if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assert node.startswith('test_') and node in functions, selector


@pytest.mark.parametrize('bad', ['missing', 'duplicate', 'nan', 'negative', 'symbol', 'odd_zip'])
def test_oi_rejects_invalid_archive_before_writing(tmp_path, bad):
    stager = _stager()
    rows = [f'{t:%Y-%m-%d %H:%M:%S},BTCUSDT,123.5' for t in pd.date_range('2026-03-01', periods=288, freq='5min')]
    if bad == 'missing': rows.pop()
    if bad == 'duplicate': rows[1] = rows[0]
    if bad == 'nan': rows[0] = rows[0].replace('123.5', 'NaN')
    if bad == 'negative': rows[0] = rows[0].replace('123.5', '-1')
    if bad == 'symbol': rows[0] = rows[0].replace('BTCUSDT', 'ETHUSDT')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as archive:
        archive.writestr('BTCUSDT-metrics-2026-03-01.csv', 'create_time,symbol,sum_open_interest\n' + '\n'.join(rows))
        if bad == 'odd_zip': archive.writestr('extra.csv', 'unexpected')
    data = buf.getvalue()
    with pytest.raises(ValueError):
        stager.stage_oi_day('2026-03-01', data, hashlib.sha256(data).hexdigest(), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('published', ['', '0' * 64 + ' *wrong.zip'])
def test_main_rejects_bad_published_oi_checksum(tmp_path, monkeypatch, published):
    import httpx
    stager = _stager()
    root = tmp_path / 'stage'
    root.mkdir()
    trade = _archive(1772323200000)
    requested = []
    def respond(request):
        url = str(request.url)
        requested.append(url)
        if 'aggTrades' in url:
            body = (hashlib.sha256(trade).hexdigest() + ' *BTCUSDT-aggTrades-2026-03-01.zip').encode() if url.endswith('.CHECKSUM') else trade
        else:
            body = published.encode()
        return httpx.Response(200, content=body, request=request)
    client = httpx.Client
    monkeypatch.setattr(stager.httpx, 'Client', lambda **kwargs: client(transport=httpx.MockTransport(respond), trust_env=False))
    monkeypatch.setattr(sys, 'argv', ['stage', '--data-dir', str(root)])
    with pytest.raises(ValueError, match='published checksum'):
        stager.main()
    assert requested[-1].endswith('BTCUSDT-metrics-2026-03-01.zip.CHECKSUM')
    assert not (root / 'btcusdt/oi_history/2026-03-01.parquet').exists()


def test_root_reparse_preflight_and_outside_temp(tmp_path, monkeypatch):
    from types import SimpleNamespace
    stager = _stager()
    with pytest.raises(ValueError):
        stager.validate_data_root(stager.ROOT)
    root = tmp_path / 'reparse'
    root.mkdir()
    original = Path.lstat
    def fake_lstat(path):
        if path == root:
            return SimpleNamespace(st_file_attributes=0x400, st_mode=original(path).st_mode)
        return original(path)
    monkeypatch.setattr(Path, 'lstat', fake_lstat)
    with pytest.raises(ValueError, match='reparse'):
        stager.validate_data_root(root)
    assert not list(root.iterdir())


def test_rejects_bad_checksum_and_wrong_day(tmp_path):
    stager = _stager()
    data = _archive(1772409600000)
    with pytest.raises(ValueError, match='checksum'):
        stager.stage_day('2026-03-01', data, '0' * 64, tmp_path)
    assert not (tmp_path / 'btcusdt/aggTrades/2026-03-01.parquet').exists()
    with pytest.raises(ValueError, match='timestamp'):
        stager.stage_day('2026-03-01', data, hashlib.sha256(data).hexdigest(), tmp_path)
