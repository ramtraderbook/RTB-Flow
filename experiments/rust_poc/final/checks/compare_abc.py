"""Independent host only. Run python -I -B compare_abc.py --bin-dir ABS [--parquet ABS]."""
import argparse
import importlib.util
import sys
import timeit
import statistics
from pathlib import Path

here = Path(__file__).resolve().parent
root = here.parents[3]
parser = argparse.ArgumentParser()
parser.add_argument('--bin-dir', type=Path, required=True)
parser.add_argument('--parquet', type=Path)
args = parser.parse_args()
if not sys.flags.isolated or 'sitecustomize' in sys.modules:
    sys.exit('Require isolated Python without sitecustomize')
sys.path[:0] = [str(args.bin_dir.resolve()), str(root), str(here), str(here.parent/'native')]
from test_differential import cases, make, oracle, exact, vp
from fused_adapter import enriched
import rtb_rust_poc

def previous(c, price):
    if not c._profile:
        return {}, None, None, None, None
    lv = c._sorted_levels()
    r = rtb_rust_poc.vp_compute_core(c._profile, lv, vp.VALUE_AREA_PCT)
    if r is None:
        return {}, None, None, None, None
    p,h,l,t = r
    return (dict(vpoc=p,vah=h,val=l,total_volume=round(t,4)), *vp._find_nearest_nodes(c._profile,price,lv), *vp._classify_shape(c._profile,p,lv))

def check(c,p):
    a=exact(oracle(c,p))
    if exact(previous(c,p))!=a or exact(enriched(c,p))!=a:
        raise ValueError(f'profile mismatch: size={len(c._profile)} price={p}')

for trades in cases():
    c=make(trades)
    for p in (0.,70000.,70005.,90000.): check(c,p)
if args.parquet:
    import pyarrow.parquet as pq
    c=make([]); n=0
    for batch in pq.ParquetFile(args.parquet).iter_batches(batch_size=1000, columns=['price','quantity','is_buyer_maker']):
        for p,q,m in zip(*(col.to_pylist() for col in batch.columns)):
            c.add_trade(float(p),float(q),bool(m)); n+=1
            if n%997==0: check(c,float(p))
        if n>=300000: break
    print('real ticks',n)
for n in (128,256,1024):
    c=make([(70000.+10*i, float(1+i%7),False) for i in range(n)])
    check(c,70005.)
    for fn in (oracle,previous,enriched):
        samples=timeit.repeat(lambda:fn(c,70005.),number=30,repeat=5)
        print(n,fn.__name__,'us including conversion',statistics.median(samples)*1e6/30,'raw seconds',samples)
