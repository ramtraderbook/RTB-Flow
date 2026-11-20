import runpy
from unittest.mock import patch


def test_lab_launcher_disables_proxy_headers():
    import uvicorn
    with patch.object(uvicorn, 'run') as run:
        runpy.run_module('backend.lab_app', run_name='__main__')
    assert run.call_args.kwargs.get('proxy_headers') is False
    assert 'forwarded_allow_ips' not in run.call_args.kwargs
