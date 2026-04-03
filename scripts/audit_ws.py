"""Quick audit of WebSocket broadcast integration."""
import os, sys
os.environ['BINANCE_API_KEY'] = 'test'
os.environ['BINANCE_API_SECRET'] = 'test'
os.environ['ANTHROPIC_API_KEY'] = 'test'
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

print("=== Checking WebSocket broadcast integration ===")
import inspect
from backend.main import _on_period_close
src = inspect.getsource(_on_period_close)
checks = [
    ('indicator_registry.on_period_close', 'Module on_period_close hook'),
    ('ws_manager_server.send_delta_update', 'WebSocket delta broadcast'),
]
for pattern, desc in checks:
    status = 'OK' if pattern in src else 'MISSING'
    print(f"  {desc}: {status}")
print()

print("=== Checking IndicatorRegistry._set behavior ===")
from backend.indicators.base import IndicatorRegistry
reg = IndicatorRegistry()
reg.set('general', 'price_high_daily', 85000.0)
reg.set('general', 'price_high_daily_tap', True)
state = reg.get_snapshot()
gen = state.get('general', {})
print(f"  price_high_daily in registry: {'price_high_daily' in gen}")
print(f"  price_high_daily_tap in registry: {'price_high_daily_tap' in gen}")
print()

print("=== Checking send_delta_update source (first 20 lines) ===")
try:
    from backend.api.ws_server import WebSocketManager
    src2 = inspect.getsource(WebSocketManager.send_delta_update)
    for line in src2.split('\n')[:20]:
        print(f"  {line}")
except Exception as e:
    print(f"  Error: {e}")
print()
print("=== Audit complete ===")
