import importlib.util
import json
import os
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest


VERIFIER = Path(__file__).with_name('verify_publisher_wheel.py')
WORKFLOW = Path(__file__).resolve().parents[2] / '.github/workflows/rust-engine-publisher-control.yml'


def test_control_job_has_60_minute_timeout():
    text = WORKFLOW.read_text(encoding='utf-8')
    assert 'jobs:\n  control:\n    timeout-minutes: 60\n' in text


def test_manual_recipe_is_pinned_and_fail_closed():
    text = WORKFLOW.read_text(encoding='utf-8')
    for required in (
        'workflow_dispatch:', 'contents: read', 'windows-2022', '3.14.4',
        '27a8e54e7ac3c57d6cbf8891f0283dfbaee97317',
        'd3e1685e979925d7b0ffacd1b3f442547686e18f',
        'refs/tags/v1.231.0', 'git status --porcelain',
        '1.97.1', 'x86_64-pc-windows-msvc', 'PYO3_PYTHON',
        'CARGO_HOME', 'CARGO_TARGET_DIR', 'UV_CACHE_DIR',
        'cargo fetch --locked', 'cargo metadata --locked --offline', 'CARGO_NET_OFFLINE',
        'IsReadOnly = $true', 'Get-FileHash $lock', "COPY_TO_SOURCE: 'true'",
        'uv build --wheel', 'verify_publisher_wheel.py',
        '--source-root', 'persist-credentials: false',
        'scripts/uv-version.sh', 'scripts/tool-version.sh capnp',
    ):
        assert required in text, required
    assert text.count('git status --porcelain') >= 2
    assert text.index('cargo fetch --locked') < text.index('uv build --wheel')
    assert text.index('uv build --wheel') < text.index('uv pip install --python')
    assert text.index('uv pip install --python') < text.index('& $verifyPython -I $verifier')
    assert 'Rust dependencies offline' in text
    assert 'uv build --wheel --python "$env:PYO3_PYTHON"' in text
    assert '$env:PUBLISHER_VERIFY_VENV = $venv' in text
    assert "os.environ['PUBLISHER_VERIFY_VENV']" in text
    assert "os.environ['PYO3_PYTHON']" in text
    assert '& $verifyPython -I -c' in text
    assert 'if: always()' in text
    assert 'working-directory: ${{ runner.temp }}' in text
    isolate = text[text.index('- name: Isolate tool state'):text.index('- name: Checkout public upstream tag')]
    assert 'working-directory: ${{ github.workspace }}' in isolate
    assert 'working-directory: upstream' not in text
    assert 'working-directory: ${{ github.workspace }}' in text
    assert text.index('Checkout public upstream tag') < text.index('Checkout verifier')
    assert 'uses: ./.github/actions/install-capnp' not in text
    assert 'uses: ./upstream/.github/actions/install-capnp' not in text
    assert 'path: upstream' not in text
    assert '$source = $env:GITHUB_WORKSPACE' in text
    for forbidden in ('contents: write', 'id-token: write', 'secrets.',
                      'upload-artifact', 'uv lock', 'update-pyproject-version',
                      'pip install nautilus', 'uv sync'):
        assert forbidden not in text, forbidden



def test_prefetch_and_offline_metadata_use_same_windows_target():
    text = WORKFLOW.read_text(encoding='utf-8')
    stage = text[text.index('- name: Prefetch locked Rust dependencies'):text.index('- name: Build source wheel')]
    commands = [shlex.split(line.strip()) for line in stage.splitlines()
                if line.strip().startswith('cargo ')]
    fetch, metadata = commands
    assert fetch[:2] == ['cargo', 'fetch']
    assert metadata[:2] == ['cargo', 'metadata']
    assert '--locked' in fetch
    assert '--locked' in metadata and '--offline' in metadata
    fetch_target = fetch[fetch.index('--target') + 1]
    metadata_target = metadata[metadata.index('--filter-platform') + 1]
    assert fetch_target == metadata_target == 'x86_64-pc-windows-msvc'


def test_windows_capnp_is_staged_and_selected_before_build():
    text = WORKFLOW.read_text(encoding='utf-8')
    assert 'https://capnproto.org/capnproto-c++-win32-1.5.0.zip' in text
    assert 'capnproto-tools-win32-1.5.0' in text
    assert '$env:PUBLISHER_CAPNP' in text
    assert '(Get-Command capnp -CommandType Application).Source' in text
    assert '$actual -ne "Cap\'n Proto version $expected"' in text
    assert 'capnp executable selection mismatch' in text
    assert text.index('capnp executable selection mismatch') < text.index('cargo fetch --locked')


def test_capnp_archive_digest_rejected_before_extraction(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', str(Path(os.environ['SystemRoot']) / 'System32'))
    text = WORKFLOW.read_text(encoding='utf-8')
    stage = text[text.index('- name: Stage official Windows Cap\'n Proto 1.5.0'):text.index('- name: Verify compiler, SDK and declared tools')]
    digest = '21501909dc051347563d4e83394eb848204f558e959501c8061dbeaaf0651988'
    assert digest in stage
    assert stage.index('Get-FileHash $archive -Algorithm SHA256') < stage.index('Expand-Archive')
    assert "throw 'Capnp archive SHA256 mismatch'" in stage
    assert 'capnpc-c++.exe' in stage
    assert 'capnproto-c++-1.5.0/src/capnp/stream.capnp' in stage
    # Execute the actual guard on modified bytes, intercepting extraction.
    start = stage.index('$archiveHash =')
    end = stage.index('\n          $bin =', start)
    fragment = stage[start:end]
    archive = tmp_path / 'tampered.zip'
    archive.write_bytes(b'not the verified archive')
    marker = tmp_path / 'extracted'
    script = ("$ErrorActionPreference = 'Stop'\n"
              f"$archive = '{archive.as_posix()}'\n$stage = '{tmp_path.as_posix()}'\n"
              f"function Expand-Archive {{ Set-Content -LiteralPath '{marker.as_posix()}' -Value extracted }}\n"
              + fragment)
    powershell = Path(os.environ['SystemRoot']) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'Capnp archive SHA256 mismatch' in result.stderr
    assert not marker.exists()


def test_locked_build_launcher_wiring():
    text = WORKFLOW.read_text(encoding='utf-8')
    assert 'runner.temp }}/publisher-control' not in text
    assert "HIGH_PRECISION: 'false'" in text
    assert "PARALLEL_BUILD: 'false'" in text
    assert 'publisher_locked_cargo.py' in text
    assert 'PUBLISHER_REAL_CARGO' in text
    assert 'PUBLISHER_CARGO_LOG' in text
    assert 'PUBLISHER_CHECKOUT = (Resolve-Path $env:GITHUB_WORKSPACE).Path' in text
    assert '--verify-receipt $env:PUBLISHER_CARGO_LOG $env:PUBLISHER_CHECKOUT' in text
    assert 'Nested cargo build evidence missing' in text
    assert text.index('Get-Command cargo') < text.index('$env:PATH =') < text.index('uv build --wheel')


def test_launcher_arguments_exit_and_negative_paths(tmp_path):
    from pip._vendor.distlib.scripts import ScriptMaker
    source = Path(__file__).with_name('publisher_locked_cargo.py')
    launcher_dir = tmp_path / 'launcher space'
    launcher_dir.mkdir()
    maker = ScriptMaker(str(source.parent), str(launcher_dir))
    maker.variants = {''}
    maker.make(source.name)
    launcher = launcher_dir / ('publisher_locked_cargo.exe' if os.name == 'nt' else 'publisher_locked_cargo')
    recorder = tmp_path / 'record.py'
    recorder.write_text('#!python -I\nimport json,os,sys\n'
                        'open(os.environ["FAKE_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\\n")\n'
                        'sys.exit(int(os.environ.get("FAKE_EXIT", "0")))\n', encoding='utf-8')
    maker = ScriptMaker(str(tmp_path), str(launcher_dir))
    maker.variants = {''}
    maker.make(recorder.name)
    fake = launcher_dir / ('record.exe' if os.name == 'nt' else 'record')
    log = tmp_path / 'observed.log'
    fake_log = tmp_path / 'fake.log'
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    env = {**os.environ, 'PUBLISHER_REAL_CARGO': str(fake),
           'PUBLISHER_CARGO_LOG': str(log), 'PUBLISHER_CHECKOUT': str(checkout),
           'FAKE_LOG': str(fake_log)}
    spec = importlib.util.spec_from_file_location('adapter', source)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    expected = adapter.EXPECTED
    def run(*args, environment=env, cwd=checkout):
        return subprocess.run([str(launcher), *args], env=environment, cwd=cwd, capture_output=True)
    def verify():
        return subprocess.run([sys.executable, '-I', str(source), '--verify-receipt', str(log), str(checkout)], capture_output=True)
    for args in (['metadata', '--offline'], ['build', '--lib', '-p', 'other'],
                 expected[:-1], [*expected, '--'], ['+nightly', *expected]):
        assert run(*args).returncode == 0
        assert not log.exists()
    assert run(*expected, cwd=tmp_path).returncode == 0
    assert not log.exists()
    assert run(*expected, environment={**env, 'FAKE_EXIT': '37'}).returncode == 37
    assert not log.exists()
    assert run(*expected).returncode == 0
    assert json.loads(fake_log.read_text().splitlines()[-1]) == adapter.EFFECTIVE
    receipt = json.loads(log.read_text())
    assert receipt == {'original_argv': expected, 'effective_argv': adapter.EFFECTIVE,
                       'cwd': str(checkout), 'returncode': 0}
    assert verify().returncode == 0
    receipt['cwd'] = str(tmp_path)
    log.write_text(json.dumps(receipt) + '\n')
    assert verify().returncode != 0  # stale or wrong-checkout evidence
    assert run('build', environment={**env, 'PUBLISHER_REAL_CARGO': str(launcher)}).returncode != 0


@pytest.mark.skipif(os.name != 'nt', reason='Windows PATH executable lookup')
def test_upstream_child_resolves_cargo_from_inherited_path(tmp_path):
    from pip._vendor.distlib.scripts import ScriptMaker
    source = Path(__file__).with_name('publisher_locked_cargo.py')
    shim_source = tmp_path / 'source'
    shim_source.mkdir()
    (shim_source / 'cargo.py').write_bytes(source.read_bytes())
    shim = tmp_path / 'shim space'
    shim.mkdir()
    maker = ScriptMaker(str(shim_source), str(shim))
    maker.variants = {''}
    maker.make('cargo.py')
    recorder = tmp_path / 'recorder.py'
    recorder.write_text('#!python -I\nimport json,os,sys\n'
                        'open(os.environ["FAKE_LOG"], "w").write(json.dumps(sys.argv[1:]))\n', encoding='utf-8')
    maker = ScriptMaker(str(tmp_path), str(shim))
    maker.variants = {''}
    maker.make('recorder.py')
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    spec = importlib.util.spec_from_file_location('adapter_path_test', source)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    log = tmp_path / 'receipt.jsonl'
    fake_log = tmp_path / 'fake.json'
    env = {**os.environ, 'PATH': str(shim) + os.pathsep + os.environ['PATH'],
           'PUBLISHER_REAL_CARGO': str(shim / 'recorder.exe'),
           'PUBLISHER_CARGO_LOG': str(log), 'PUBLISHER_CHECKOUT': str(checkout),
           'FAKE_LOG': str(fake_log)}
    child = 'import json,subprocess,sys; sys.exit(subprocess.run(["cargo", *json.loads(sys.argv[1])]).returncode)'
    result = subprocess.run([sys.executable, '-I', '-c', child, json.dumps(adapter.EXPECTED)],
                            cwd=checkout, env=env, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(fake_log.read_text()) == adapter.EFFECTIVE
    adapter.verify_receipt(log, checkout)


def load_verifier():
    spec = importlib.util.spec_from_file_location('publisher_wheel_verifier', VERIFIER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wheel_binary_identity_and_fail_closed(tmp_path):
    verifier = load_verifier()
    root = tmp_path / 'site-packages'
    paths = ['nautilus_trader/common/component.pyd', 'nautilus_trader/backtest/engine.pyd']
    wheel = tmp_path / 'control.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for path in paths:
            archive.writestr(path, path.encode())
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.encode())
    origins = {path: root / path for path in paths}
    with pytest.raises(ValueError, match='two distinct'):
        verifier.verify_origins(wheel, root, {})
    evidence = verifier.verify_origins(wheel, root, origins)
    assert set(evidence) == set(paths)
    (root / paths[0]).write_bytes(b'tampered')
    with pytest.raises(ValueError, match='hash mismatch'):
        verifier.verify_origins(wheel, root, origins)
    with pytest.raises(ValueError, match='outside'):
        verifier.verify_origins(wheel, root, {paths[0]: tmp_path / 'outside.pyd', paths[1]: root / paths[1]})
