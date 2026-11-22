"""Supervisor import must not terminate pytest when requests is absent."""
import subprocess
import sys


def test_import_without_requests_does_not_exit():
    code = "import sys; sys.modules['requests'] = None; import scripts.supervisor; print('imported')"
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, 'imported\n', '')


def test_cli_without_requests_preserves_error():
    code = "import runpy, sys; sys.modules['requests'] = None; sys.argv = ['scripts/supervisor.py', '--help']; runpy.run_path('scripts/supervisor.py', run_name='__main__')"
    result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, encoding='utf-8')
    assert (result.returncode, result.stdout, result.stderr) == (1, "Error: instala 'requests' → pip install requests\n", '')
