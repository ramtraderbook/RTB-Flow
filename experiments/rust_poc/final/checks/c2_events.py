"""Read-only observations attached to a fresh instrumented Replay child."""
import hashlib
import json
from collections import Counter


def attach():
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy as S
    import dataclasses
    digest = hashlib.sha256(); counts = Counter(); clock = [None]
    def record(kind, payload):
        row=json.dumps([kind,payload],sort_keys=True,default=str,separators=(',',':')).encode()
        digest.update(len(row).to_bytes(8,'big')); digest.update(row); counts[kind]+=1
    start=S.on_start
    def started(self):
        clock[0]=self.clock.timestamp_ns
        return start(self)
    S.on_start=started
    ev=S._evaluate
    def evaluate(self,*args,**kw):
        n=len(self.signals); result=ev(self,*args,**kw)
        for s in self.signals[n:]: record('signal',dataclasses.asdict(s) if dataclasses.is_dataclass(s) else vars(s))
        return result
    S._evaluate=evaluate
    def hook(kind,old):
        def observe(self,event):
            fields=('ts_event','ts_init','client_order_id','venue_order_id','position_id','order_side','order_type','last_qty','last_px','quantity','price','commission','realized_pnl')
            record(kind,{k:str(getattr(event,k)) for k in fields if hasattr(event,k)})
            return old(self,event)
        return observe
    for kind in ('on_order_initialized','on_order_submitted','on_order_accepted','on_order_filled','on_order_rejected','on_order_denied','on_order_canceled','on_order_expired','on_position_opened','on_position_changed','on_position_closed'):
        if hasattr(S,kind): setattr(S,kind,hook(kind,getattr(S,kind)))
    return (lambda: clock[0]() if clock[0] else None), (lambda: {'events':dict(counts),'event_hash':digest.hexdigest()})
