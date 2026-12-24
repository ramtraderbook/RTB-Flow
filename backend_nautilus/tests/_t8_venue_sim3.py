"""ROUND 3: heavier faults, owner faults counted, venue-healthy exposure. Independent event-time venue simulator for live intrabar protection.
usage: venue_sim.py TREE TMP N [first_seed] [--trace]"""
import sys,random,logging,heapq,itertools,traceback,json,math
from types import SimpleNamespace as NS
from pathlib import Path
from collections import Counter
root,tmp,N=sys.argv[1],Path(sys.argv[2]),int(sys.argv[3]); first=int(sys.argv[4]) if len(sys.argv)>4 and sys.argv[4].isdigit() else 0
TR='--trace' in sys.argv; sys.path.insert(0,root); logging.disable(logging.NOTSET)
sys.stdout.reconfigure(errors='replace')
crit=Counter()
class Hd(logging.Handler):
    def emit(self,r):
        if r.levelno>=50: crit[r.getMessage()[:70]]+=1
        if TR and r.levelno>=30: print('      LOG',r.levelname,r.getMessage()[:170])
logging.getLogger().handlers=[Hd()]; logging.getLogger().setLevel(30)
from backend_nautilus.tests import test_intrabar_partial_entries as H
from backend_nautilus.signals.exit_manager import ExitSignal
from nautilus_trader.model.enums import OrderSide,OrderStatus
for _n in list(logging.root.manager.loggerDict):
    _l=logging.getLogger(_n); _l.handlers=[]; _l.propagate=True; _l.setLevel(30)
logging.getLogger().handlers=[Hd()]
tmp.mkdir(parents=True,exist_ok=True); B=H._BASE_MS
class V(H._Venue):
    """Latency queue on top of the harness order objects; venue truth is kept here."""
    def boot(s,rng,cfg):
        s.r=rng; s.cfg=cfg; s.q=[]; s.n=itertools.count(); s.t=0; s.trig=set(); s.active=set(); s.px=50000.0; s.stat=Counter(); s.enforce_reduce_only=True; s.log=[]; s.done=set(); s.healthy=False; s.sent=[]
    def at(s,dt,f): heapq.heappush(s.q,(s.t+max(1,int(dt)),next(s.n),f))
    def lat(s): return s.r.choice([3,15,40,120,300]) if not s.cfg.get('fixed') else s.cfg['fixed']
    def L(s,*a):
        s.log.append((s.t,)+a)
        if TR: print('  ',s.t,*a,'net',round(s.net,3))
    def submit_order(s,o):
        s._orders[str(o.client_order_id)]=o; s.submissions.append(o); s.sent.append((s.t,o)); s.L('SUBMIT',o.client_order_id,float(o.quantity),o.tags[0]); s.at(s.lat(),lambda:s.arrive(o)); return True
    def close_all_positions(s,iid=None,**k):
        q=abs(s.net); 
        if q<=1e-12: return True
        o=s.factory.market(instrument_id=s._instrument.id,order_side=OrderSide.SELL if s.net>0 else OrderSide.BUY,quantity=s._instrument.make_qty(q),reduce_only=True,tags=['RTB-LEG:exit:close_all'])
        s.close_orders.append(o); s.submit_order(o); return True
    def cancel_order(s,o):
        o.is_pending_cancel=True; s.L('CANCEL_REQ',o.client_order_id); s.at(s.lat(),lambda:s.cancel_arrive(o)); return True
    def cancel_arrive(s,o):
        if o.is_closed: return
        if str(o.client_order_id) in s.trig or str(o.client_order_id) not in s.active:
            o.is_pending_cancel=False; s.L('CANCEL_REJECTED',o.client_order_id); s.strategy.on_order_cancel_rejected(NS(client_order_id=o.client_order_id,reason='Unknown order sent',ts_event=s._now_ns(s.t))); return
        s.active.discard(str(o.client_order_id)); s.L('CANCELED',o.client_order_id); s._finish_cancel(o,s.t)
    def rej(s,o,why): s.L('REJECT',o.client_order_id,o.tags[0],why); s.active.discard(str(o.client_order_id)); s.reject_order(o,s.t,why)
    def beyond(s,o):
        p=float(o.trigger_price); return s.px<=p if o.side==OrderSide.SELL else s.px>=p
    def arrive(s,o):
        if o.is_closed: return
        k=o.order_type.name; f=not s.healthy
        if k=='STOP_MARKET':
            if s.beyond(o): s.stat['stop-2021']+=1; return s.rej(o,'{"code":-2021,"msg":"Order would immediately trigger."}')
            if f and s.r.random()<s.cfg['p_stop_rej']: return s.rej(o,'{"code":-1008,"msg":"overloaded"}')
        elif o in s.close_orders or (o.is_reduce_only and k=='MARKET'):
            if abs(s.net)<1e-12: s.stat['close_when_flat']+=1; return s.rej(o,'{"code":-2022,"msg":"ReduceOnly Order is rejected."}')
            if f and s.r.random()<s.cfg['p_close_rej']: s.stat['close_rej']+=1; return s.rej(o,'{"code":-1008,"msg":"overloaded"}')
        elif 'take_profit' in o.tags[0] and f and s.r.random()<.05: return s.rej(o,'overloaded')
        s.active.add(str(o.client_order_id)); o.is_pending_cancel=o.is_pending_cancel; s.L('ACCEPT',o.client_order_id); s.accept(o,s.t)
        if f and s.r.random()<(.4 if '--heavy' in sys.argv else .05): s.at(s.lat(),lambda:None if o.is_closed else s.strategy.on_order_accepted(NS(client_order_id=o.client_order_id,ts_event=s._now_ns(s.t))))  # duplicate
        if k=='MARKET': s.slices(o)
        elif 'RTB-LEG:entry' in o.tags: s.slices(o,entry=True)
    def slices(s,o,entry=False):
        left=float(o.quantity); n=s.r.choice([1,2,3,4]); d=s.r.choice([0,5,60,400]) if not entry else s.r.choice(([1,10,60,250] if '--heavy' not in sys.argv else [1,60,250,900,2500])); t=1
        for i in range(n):
            q=round(left if i==n-1 else max(.001,round(left/(n-i)*s.r.uniform(.5,1.4),3)),3); q=min(q,left); left=round(left-q,3)
            if q>0: s.at(t,lambda q=q:s.fil(o,q)); t+=d+1
        s.at(t+1,lambda:s.finish(o))
    def finish(s,o):
        if not o.is_closed: s.active.discard(str(o.client_order_id)); s.L('EXPIRE',o.client_order_id,'remainder'); s.expire_order(o,s.t)
    def fil(s,o,q):
        if o.is_closed: return
        q=min(q,float(o.leaves_qty)); 
        if o.is_reduce_only:
            red=(o.side==OrderSide.SELL and s.net>1e-12) or (o.side==OrderSide.BUY and s.net<-1e-12)
            q2=min(q,abs(s.net)) if red else 0.0
            if q2<q-1e-9: s.stat['reduce_only_clipped']+=1
            q=round(q2,3)
            if q<=1e-9: return
        s.L('FILL',o.client_order_id,q,o.tags[0]); s.fill_order(o,q,s.px,s.t)
    def market(s,px):
        s.px=px
        for c in list(s.active):
            o=s._orders[c]
            if o.is_closed: s.active.discard(c); continue
            if o.order_type.name=='STOP_MARKET' and c not in s.trig and s.beyond(o): s.trig.add(c); s.stat['triggered']+=1; s.L('TRIGGER',c); s.slices(o)
            elif 'take_profit' in o.tags[0] and (px>=float(o.price) if o.side==OrderSide.SELL else px<=float(o.price)) and s.r.random()<.5: s.fil(o,round(min(float(o.leaves_qty),s.r.choice([.001,.01,.03,.1])),3))
    def run_to(s,t):
        while s.q and s.q[0][0]<=t: s.t,_,f=heapq.heappop(s.q); f()
        s.t=t
if '--realcache' in sys.argv or globals().get('REALCACHE'):
    # Nautilus Cache.orders_open: only accepted/working orders, never INITIALIZED/SUBMITTED ones
    # the real Strategy.submit_order publishes OrderInitialized first (strategy.pyx), also for close_all_positions
    _so=V.submit_order
    def _init(s,o):
        ev=NS(client_order_id=o.client_order_id,instrument_id=s._instrument.id,reduce_only=o.is_reduce_only,ts_event=s._now_ns(s.t)); s.strategy.on_order_initialized(ev); r=_so(s,o); s.at(1,lambda:None if o.is_closed else s.strategy.on_order_submitted(ev)); return r
    V.submit_order=_init
    V.orders_open=lambda s,instrument_id=None,**k:[o for o in s._orders.values() if o._accepted and not o.is_closed]
H._Venue=V
def protected(v):
    st=sum(float(o.leaves_qty) for o in v._orders.values() if o.order_type.name=='STOP_MARKET' and not o.is_closed and str(o.client_order_id) in v.active)
    cl=[o for o in v._orders.values() if o.order_type.name=='MARKET' and o.is_reduce_only and not o.is_closed]
    return st,sum(float(o.leaves_qty) for o in cl),cl
def seq(seed):
    r=random.Random(seed*7919+13); d=r.choice(['LONG','SHORT']); sg=1 if d=='LONG' else -1; eo=r.choice(['market','limit_ioc','limit_fok']); tp=r.choice([30.0,50.0,100.0])
    s,v,_=H._build(tmp,'x%d'%(seed%50),entry_order=eo,direction=d,live=True,tp1_close_pct=tp,mode=r.choice(['on_change','interval'])); 
    cfg=dict(**(dict(p_stop_rej=r.choice([0,.1,.4]),p_close_rej=r.choice([0,.3,.8,1.0]),p_kill=r.choice([0,.004,.02])) if '--heavy' not in sys.argv else dict(p_stop_rej=r.choice([0,.3,.6,.9,1.0]),p_close_rej=r.choice([0,.5,.8,.95,1.0]),p_kill=r.choice([0,.01,.04]))))
    if '--clean' in sys.argv: cfg=dict(p_stop_rej=0,p_close_rej=0,p_kill=0)
    v.boot(r,cfg); s._t=0
    s._bridge._adapter.set('ohlcv_close',50000.0); v.t=1000; s.on_trade_tick(H._trade_tick(1000,50000.0)); s.on_quote_tick(H._quote(1005,50000.0)); v.t=1010
    if eo=='market': s.on_trade_tick(H._trade_tick(1010,50000.0))
    else: s.on_quote_tick(H._quote(1010,50000.0))
    if not v.tagged('RTB-LEG:entry'): return {'noentry':1},None
    px=50000.0; T=1010; end=T+r.choice([3000,8000,20000]); calm=end+75000; un=0;mx=0;mxclose=0; out=Counter(); lastpos=None; ncl=0; perwin=Counter()
    shape=r.choice(['cross','cross','walk','target','dip'])
    if TR: print('SEED',seed,d,eo,tp,cfg,shape,'stop',50000-sg*250)
    while T<calm:
        dt=20 if T<end else 100; T+=dt; v.healthy=T>=end
        if T<end:
            px+=r.gauss(0,8); 
            if shape=='cross' and r.random()<.01: px=50000-sg*r.choice([251,260,400])
            if shape=='dip' and r.random()<.02: px=50000-sg*252 if r.random()<.5 else 50000-sg*200
            if shape=='target' and r.random()<.03: px=50000+sg*r.choice([500,501,750,760])
            if r.random()<.02: px=50000.0
        else:
            px=50000.0 if not cfg.get('stay') else px
        v.run_to(T); v.market(round(px,1))
        if T<end and r.random()<cfg['p_kill']:
            c=[o for o in v._orders.values() if o.order_type.name=='STOP_MARKET' and str(o.client_order_id) in v.active and str(o.client_order_id) not in v.trig and not o.is_closed]
            if c: o=r.choice(c); v.active.discard(str(o.client_order_id)); v.L('VENUE_KILL',o.client_order_id); (v._finish_cancel(o,T) if r.random()<.5 else v.expire_order(o,T))
        if T<end and r.random()<.002 and s._current_position is not None and s._native_open_trade is not None and not s._pending_native_exit_blocks_conditions(): v.L('CONDITION_EXIT'); s._submit_native_exit(ExitSignal('max_hold_time',px),px,B+T)
        if r.random()<.8 or T>=end:
            tt=T-r.choice([0,0,0,150]) if T<end else T
            s.on_trade_tick(H._trade_tick(tt,round(px,1)))
        s.on_quote_tick(H._quote(T,round(px,1)))
        st,cl,co=protected(v); net=abs(v.net)
        if net>1e-9 and st+cl+1e-9<net: un+=dt; mx=max(mx,un)
        else: un=0
        if v.net*sg<-1e-9: out['REVERSED']=1
        tps=[o for o in v._orders.values() if 'take_profit' in o.tags[0] and not o.is_closed and not o.is_pending_cancel and str(o.client_order_id) in v.active]
        if net>1e-9 and sum(float(o.leaves_qty) for o in tps)>net+1e-9: tover=out['_t']=out['_t']+dt; out['_tm']=max(out['_tm'],tover)
        else: out['_t']=0
        if len(co)>1: out['two_market_closes_live']=1
        if st+cl>net+1e-9 and len(co)>1: out['double_close']=1
        for o in co: pass
    nc=[t for t,o in v.sent if o in v.close_orders]; burst=max((sum(1 for y in nc if x<=y<x+1000) for x in nc),default=0)
    ns=[t for t,o in v.sent if o.order_type.name=='STOP_MARKET']; bs=max((sum(1 for y in ns if x<=y<x+1000) for x in ns),default=0)
    if out['_tm']>1000: out['TARGETS_EXCEED>1s']=1
    del out['_t']; del out['_tm']
    if v.tagged('RTB-LEG:reconcile_stale_fill'): out['late_entry_after_flat']=1
    net=abs(v.net); st,cl,co=protected(v)
    ow=s._protection_owner() if hasattr(s,'_protection_owner') else None
    if ow is not None and ow.faults:
        out['OWNER_FAULT']=len(ow.faults); fk[repr(ow.faults[0])[:90]]+=1
    out['max_uncovered_ms']=mx; out['close_burst_1s']=burst; out['stop_burst_1s']=bs
    if net>1e-9:
        if st+cl+1e-9<net: out['UNCOVERED_END']=1
        else: out['open_covered']=1
        p=s._pending_native_exit
        if p is not None and p.get('source')!='bracket_fill' and not co: out['STUCK_PENDING']=1
    else:
        out['flat']=1; e=sum(f['qty'] for f in v.fills if f['is_entry']); x=sum(f['qty'] for f in v.fills if not f['is_entry']); fee=sum(f['commission'] for f in v.fills)
        tr=s.native_trade_history; le=sum(float(t['entry_quantity']) for t in tr); lx=sum(float(t.get('exit_fill_quantity') or 0) for t in tr); lf=sum(float(t.get('entry_fee') or 0)+float(t.get('exit_fee') or 0) for t in tr)
        if abs(le-e)>1e-9 or abs(lx-x)>1e-9: out['LEDGER_QTY'+('_late' if out.get('late_entry_after_flat') else '')]=1
        if abs(lf-fee)>1e-6: out['LEDGER_FEE'+('_late' if out.get('late_entry_after_flat') else '')]=1
        if any(t.get('status')!='CLOSED' for t in tr): out['LEDGER_OPEN_ROW']=1
        if s._current_position is not None or s._native_open_trade is not None or s._pending_native_exit is not None or s._pending_intrabar_stop_exit is not None: out['STUCK_STATE_FLAT']=1
        if [o for o in v._orders.values() if not o.is_closed and str(o.client_order_id) in v.active]: out['ORPHAN_ORDER']=1
        if TR: print('ledger',[(t['status'],t['entry_quantity'],t.get('exit_fill_quantity'),t.get('exit_reason'),round(float(t.get('entry_fee') or 0),4),round(float(t.get('exit_fee') or 0),4)) for t in tr],'venue',e,x,round(fee,4),'ledfee',round(lf,4))
    if TR: print('END',dict(out),dict(v.stat),'pend',s._pending_native_exit,'stopexit',s._pending_intrabar_stop_exit)
    return out,v.stat
fk=Counter(); tot=Counter(); mxs=[]; ex={}; un=[]; cb=[]; sb=[]; st=Counter()
for i in range(first,first+N):
    try: o,vs=seq(i)
    except Exception as e:
        tot['EXC '+type(e).__name__]+=1; ex.setdefault('EXC',[]).append((i,traceback.format_exc()[-300:])); continue
    if vs: st.update(vs)
    un.append(o.get('max_uncovered_ms',0)); cb.append(o.get('close_burst_1s',0)); sb.append(o.get('stop_burst_1s',0))
    for k,x in o.items():
        if k in('max_uncovered_ms','close_burst_1s','stop_burst_1s'): continue
        tot[k]+=1; ex.setdefault(k,[]).append(i)
    if 'late_entry_after_flat' not in o:
        mxs.append((o.get('max_uncovered_ms',0),i))
        for k in('UNCOVERED_END','ORPHAN_ORDER','TARGETS_EXCEED>1s'):
            if k in o: tot[k+' (no late entry)']+=1
    if o.get('max_uncovered_ms',0)>1500: tot['uncovered>1.5s']+=1; ex.setdefault('uncovered>1.5s',[]).append(i)
    if o.get('close_burst_1s',0)>4: tot['close_storm>4/s']+=1; ex.setdefault('close_storm>4/s',[]).append(i)
u=sorted(un); q=lambda p:u[min(len(u)-1,int(p*len(u)))] if u else None
print('TOTAL',N,dict(tot)); print('uncovered ms p50/p90/p99/max',q(.5),q(.9),q(.99),u[-1] if u else None,'| close burst max',max(cb,default=0),'| stop burst max',max(sb,default=0)); print('venue',dict(st)); print('CRITICAL',dict(crit.most_common(8)))
print('EXAMPLES',{k:v[:6] for k,v in ex.items() if k not in('flat','open_covered','noentry')})

mxs.sort(reverse=True); print('longest uncovered without a late entry (ms,seed)',mxs[:6],'over 3 s:',sum(m>3000 for m,_ in mxs),'over 10 s:',sum(m>10000 for m,_ in mxs))

print('SWALLOWED FAULTS',dict(fk.most_common(6)))
