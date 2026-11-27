"""Run with isolated Python -I -B, passing the directory holding C or C2."""
import itertools
import random
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path[:0] = [str(Path(sys.argv[1]).resolve()), str(here), str(here.parent/'native'), str(here.parents[3])]
from test_differential import make, exact, oracle
from fused_adapter import enriched

nan, inf = float('nan'), float('inf')
rows = [(1.,1.,nan),(nan,1.,1.),(1.,nan,1.),(nan,nan,nan),(0.,0.,nan),(1.,1.,inf),(1.,1.,-inf),(inf,1.,1.),(-inf,1.,1.),(0.,-0.,0.)]
rng = random.Random(316279)
errors = total = 0
for i in range(1010):
    vols = rows[i] if i<len(rows) else rng.choices([0.,-0.,1.,5e-324,1e308,2.,nan,inf], k=rng.randrange(3,18))
    pairs = [(70000.+j*20, v, False) for j,v in enumerate(vols)]
    if i>=len(rows): rng.shuffle(pairs)
    for price in (70000.,70030.):
        def outcome(fn):
            try: return ('ok',fn(make(pairs),price))
            except Exception as exc: return ('exception',type(exc).__name__,exc.args)
        a,b = outcome(oracle),outcome(enriched)
        same = exact(a)==exact(b)
        if price==70000. and i<len(rows): print(vols,repr(a),repr(b),same)
        if not same and errors<5: print('DIFF',i,pairs,price,repr(a),repr(b))
        errors+=not same; total+=1
print('comparisons',total,'differences',errors)
sys.exit(bool(errors))
