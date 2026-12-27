"""S25: signed reconciliation on the actual stock testnet client must follow clock changes."""
from backend_nautilus.tests import test_t18_real_node as T18
from backend_nautilus.tests.test_t18_real_node import live_loop
import pytest


def test_healthy_stock_bar_close_refreshes_offset_without_detached_task_error(tmp_path, monkeypatch, live_loop):
    from nautilus_trader.live import node as nm
    from scripts import run_live_nautilus as runner
    name = 'stock_refresh_bar'
    T18._offline_launcher(monkeypatch, runner, tmp_path, name, mode='bar_close')
    T18._testnet_env(monkeypatch, armed=True)
    def boundary(*a, **k):
        raise T18._BoundaryReached('before network')
    monkeypatch.setattr(runner, '_handle_testnet_reconciliation', boundary)
    nodes = T18._run_launcher(monkeypatch, runner, nm, argv=T18._testnet_argv(name,tmp_path))
    with pytest.raises(T18._BoundaryReached, match='before network'):
        runner.main()
    node, = nodes
    client = next(iter(node.kernel.exec_engine._clients.values()))
    reads = []
    async def server_time():
        reads.append(client._clock.timestamp_ms())
        return reads[-1] - 4_000
    monkeypatch.setattr(client._http_market,'request_server_time',server_time)
    assert live_loop.run_until_complete(client.rtb_refresh_clock_offset())
    assert reads and 3_000 <= client.rtb_clock_offset_ms() <= 5_000
    local = client._clock.timestamp_ms()
    assert 3_000 <= local - int(client._futures_http_account._timestamp()) <= 5_000
