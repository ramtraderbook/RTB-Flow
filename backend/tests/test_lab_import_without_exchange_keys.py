"""Lab starts without exchange credentials; Data remains fail-fast."""
import os
import subprocess
import sys


def test_lab_import_health_and_data_import_without_exchange_keys():
    env = os.environ.copy()
    env.pop('BINANCE_API_KEY', None)
    env.pop('BINANCE_API_SECRET', None)
    lab = subprocess.run([sys.executable, '-B', '-c',
        "import backend.lab_app; from fastapi.testclient import TestClient; "
        "print(TestClient(backend.lab_app.app).get('/api/lab/health').status_code)"],
        env=env, capture_output=True, text=True)
    assert lab.returncode == 0, lab.stderr
    assert lab.stdout.strip().endswith('200')
    data = subprocess.run([sys.executable, '-B', '-c', 'import backend.main'],
        env=env, capture_output=True, text=True)
    assert data.returncode != 0
    assert 'binance_api_key' in data.stderr and 'binance_api_secret' in data.stderr
