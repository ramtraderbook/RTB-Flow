import httpx,zipfile,io,hashlib,time,datetime as D,numpy as np,pandas as pd
from concurrent.futures import ThreadPoolExecutor
c=httpx.Client(timeout=60);B='https://data.binance.vision/data/futures/um/daily/bookDepth/BTCUSDT/BTCUSDT-bookDepth-'
def g(d):
    for i in range(6):
        try:
            r=c.get(B+f'{d}.zip')
            if r.status_code==404:return d,None
            r.raise_for_status();assert hashlib.sha256(r.content).hexdigest()==c.get(B+f'{d}.zip.CHECKSUM').text.split()[0]
            z=zipfile.ZipFile(io.BytesIO(r.content));x=pd.read_csv(io.BytesIO(z.read(z.namelist()[0])));x['timestamp']=pd.to_datetime(x.timestamp,utc=True).astype('datetime64[ms, UTC]').astype('int64');x['p']=x.percentage.round(2)
            w=x[x.p.abs()>=1].pivot_table(index='timestamp',columns='p',values='depth',aggfunc='last');return d,w
        except (httpx.HTTPError,AssertionError) as e:err=e;time.sleep(2*(i+1))
    raise err
days=[D.date(2023,1,1)+D.timedelta(i) for i in range((D.date(2026,12,18)-D.date(2023,1,1)).days+1)]
with ThreadPoolExecutor(6) as p:X=list(p.map(g,days))
print('faltan',[str(d) for d,w in X if w is None]);W=pd.concat([w for _,w in X if w is not None]).sort_index();W=W[~W.index.duplicated()];W.columns=[f'{"b" if k<0 else "a"}{int(abs(k))}' for k in W.columns];W=W.reset_index().rename(columns={'timestamp':'ts'})
bad=(W.drop(columns='ts')<=0).any(axis=1)|W.isna().any(axis=1);print('filas',len(W),'malas',int(bad.sum()));W=W[~bad]
W['h']=(W.ts-1577836800000)//3600000;H=W.groupby('h').mean().drop(columns='ts');H['n']=W.groupby('h').size();H.to_parquet('dom_hourly.parquet');full=np.arange(26304,26304+len(days)*24);print('horas',len(H),'faltan',len(set(full)-set(H.index)),'n<60',int((H.n<60).sum()))
