import numpy as np,pandas as pd,sys
mode=sys.argv[1];z=np.load('hourly.npz');Q=pd.read_parquet(f'pred_{mode}.parquet');t=Q.index;n=len(t);o5=z['o5'];F=z['F'];i0=int(np.argmax(t>='2021-01-01'));i1=int(np.argmax(t>='2026-12-15'))
idx=np.arange(i0,i1);idx=idx[t[idx].hour%4==0];ent=o5[idx+1];nx=np.r_[idx[1:],i1];R=(o5[nx+1]/ent-1)*1e4;cf=np.r_[0,np.cumsum(F)];fu=cf[nx+2]-cf[idx+2]
def N(x):return x/x.rolling(1440,min_periods=168).std()
S={k:N(Q[k]).to_numpy()[idx] for k in Q};S={k:np.nan_to_num(v) for k,v in S.items()};avg=lambda ks:np.mean([S[k] for k in ks],0)
def pos(sig):
    w=np.clip(sig,-1,1);p=np.empty(len(w));c=0.
    for i,v in enumerate(w):
        if abs(v-c)>.25:c=v
        p[i]=c
    return p
def pnl(p,c=6.5):return p*R-p*fu-c*np.abs(np.diff(p,prepend=0))
yr=t[idx].year.to_numpy();qt=yr*4+t[idx].quarter.to_numpy();AN=2190
def st(x):cu=np.cumsum(x);return x.mean()*AN/100,x.mean()/x.std()*AN**.5,(np.maximum.accumulate(np.r_[0,cu])[1:]-cu).max()/100
def line(n,p,c=6.5):
    x=pnl(p,c);a,s,d=st(x);bq=max(set(qt),key=lambda q:x[qt==q].sum());print(f'{n:16} anual {a:6.1f}% Sharpe {s:5.2f} caida {d:5.1f}% 24-26 {st(x[yr>=2024])[0]:6.1f}% ({st(x[yr>=2024])[1]:.2f}) sin mejor trim {x[qt!=bq].mean()*AN/100:6.1f}% |pos| {np.abs(p).mean():.2f} neta {p.mean():+.2f} giro/a {np.abs(np.diff(p,prepend=0)).sum()/len(p)*AN:.0f} | '+' '.join(f'{y}:{st(x[yr==y])[0]:.0f}' for y in range(2021,2027)));return x
sg=avg(list(S));p=pos(sg);x=line('PRIMARIA',p)
g=np.random.default_rng(9);nu=[pnl(np.roll(p,g.integers(180,len(p)-180))).mean() for _ in range(5000)];print('p desplazamiento',(1+np.sum(np.array(nu)>=x.mean()))/5001,'azar anual',round(np.mean(nu)*AN/100,1),'sd',round(np.std(nu)*AN/100,1))
f=pd.DataFrame(dict(s=sg,r=R)).assign(d=lambda d:pd.qcut(d.s,10,labels=False));print('bruto 4h por decil',f.groupby('d').r.mean().round(1).tolist())
if mode=='real':
    line('costo 2',p,2.);line('costo 10',p,10.)
    for k in('flow','all','ridge','gbm','_8_','_24_','_72_'):line('fam '+k,pos(avg([c for c in S if k in c])))
    for k in S:line(k,pos(S[k]))
