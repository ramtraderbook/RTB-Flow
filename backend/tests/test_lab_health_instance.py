from fastapi.testclient import TestClient


def test_health_reports_current_instance(monkeypatch):
    from backend.lab_app import create_lab_app
    monkeypatch.delenv('RTB_LAB_GENERATOR', raising=False)
    monkeypatch.delenv('RTB_LAB_AI', raising=False)
    client = TestClient(create_lab_app())
    monkeypatch.setenv('RTB_LAB_INSTANCE_TOKEN', 'instance-one')
    assert client.get('/api/lab/health').json() == {'service': 'rtb-flow-lab', 'status': 'ok', 'instance': 'instance-one'}
    monkeypatch.delenv('RTB_LAB_INSTANCE_TOKEN')
    assert client.get('/api/lab/health').json()['instance'] is None
