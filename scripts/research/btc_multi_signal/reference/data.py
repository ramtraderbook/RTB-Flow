import numpy as np,pandas as pd,datetime as D,os,json
R='D:/RTB-Flow/results/research_data/btcusdt/';S=D.date(2020,1,1);E=D.date(2026,12,18);nd=(E-S).days+1;N=nd*1440;t0=int(D.datetime(2020,1,1,tzinfo=D.timezone.utc).timestamp()*1000)
o,h,l,c=(np.full(N,np.nan) for _ in range(4));T=np.zeros((nd*24,8));ext=np.zeros((nd*24,4));lev=np.full((nd,5),np.nan);wk=np.full((nd,3),np.nan);prof=[]
def va(v):
    i=v.index.min();a=np.zeros((v.index.max()-i)//10+1);a[(v.index-i)//10]=v.to_numpy();p=int(a.argmax());x=y=p;s=a[p];g=.7*a.sum()
    while s<g:
        u=a[y+1] if y+1<len(a) else -1;d=a[x-1] if x>0 else -1
        if u>=d:y+=1;s+=u
        if d>=u:x-=1;s+=d
    return i+x*10,i+y*10+10,i+p*10+5
for i in range(nd):
    d=str(S+D.timedelta(i));p=next(q for q in(R+f'klines_1m/{d}.parquet',f'D:/RTB-Flow/data/btcusdt/klines_1m/{d}.parquet') if os.path.exists(q));x=pd.read_parquet(p);tc='open_time' if 'open_time' in x else x.columns[0];k=((x[tc].astype('int64')-t0)//60000).to_numpy()
    for a,b in((o,'open'),(h,'high'),(l,'low'),(c,'close')):a[k]=x[b].astype(float)
    x=pd.read_parquet(R+f'footprint_1m/{d}.sz.parquet');k=((x.minute_ms-t0)//3600000).to_numpy()
    for j,q in enumerate([f'q_{s}_t{z}' for s in('buy','sell') for z in range(4)]):T[:,j]+=np.bincount(k,x[q],minlength=nd*24)
    f=pd.read_parquet(R+f'footprint_1m/{d}.fp.parquet');v=f.groupby('bucket')[['buy','sell']].sum().sum(1);lev[i]=[*va(v),v.index.min(),v.index.max()+10];prof.append(v)
    if (S+D.timedelta(i)).weekday()==6 and i>=6:wk[i]=va(pd.concat(prof[-7:]).groupby(level=0).sum())
    prof=prof[-7:];hr=((f.minute_ms-t0)//3600000).to_numpy();g=f.groupby(hr).bucket;lo=g.transform('min');hi=g.transform('max');w=(hi-lo)*.2;A=f.bucket<=lo+w;B=f.bucket>=hi-w
    for j,(m,q) in enumerate(((A,'buy'),(A,'sell'),(B,'buy'),(B,'sell'))):ext[:,j]+=np.bincount(hr[m.to_numpy()],f[q].to_numpy()[m.to_numpy()],minlength=nd*24)
F=np.zeros(N)
fr=json.load(open(R+'funding_rates_2020_2026.json'))['rows'];ft=np.array([round((a-t0)/28800000)*480 for a,_ in fr]);fv=np.array([b for _,b in fr])*1e4;m=(ft>=0)&(ft<N);F[ft[m]]=fv[m]
q=pd.read_parquet(R+'futures_metrics_5m.parquet');H=t0+np.arange(1,nd*24+1)*3600000;j=np.searchsorted(q.ts.to_numpy(),H-600000,'right')-1;M=q[['sum_open_interest','sum_toptrader_long_short_ratio','count_long_short_ratio']].where(lambda z:z>0).to_numpy()[np.maximum(j,0)];M[(j<0)|(H-q.ts.to_numpy()[np.maximum(j,0)]>3600000)]=np.nan
C=pd.Series(c).ffill().to_numpy();oo=pd.Series(o).bfill().ffill().to_numpy();np.savez('hourly.npz',pc=C[59::60],hi=np.nanmax(h.reshape(-1,60),1),lo=np.nanmin(l.reshape(-1,60),1),T=T,ext=ext,lev=lev,wk=pd.DataFrame(wk).ffill().to_numpy(),F=F.reshape(-1,60).sum(1),M=M,o5=oo[5::60]);print('ok',nd,np.isnan(o).sum())
