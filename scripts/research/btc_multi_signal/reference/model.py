import numpy as np,pandas as pd,datetime as D,sys,time,json
from sklearn.linear_model import Ridge
import lightgbm as lgb
mode=sys.argv[1] if len(sys.argv)>1 else 'real'
z=np.load('hourly.npz');n=len(z['pc']);t=pd.date_range('2020-01-01',periods=n,freq='h')+pd.Timedelta(hours=1) # decision time = hour close
s=lambda a:pd.Series(a,index=t);lp=np.log(s(z['pc']));T=z['T'];B=[s(T[:,j]) for j in range(4)];K=[s(T[:,4+j]) for j in range(4)];X_=z['ext'];e=[s(X_[:,j]) for j in range(4)];hi,lo=s(z['hi']),s(z['lo'])
r1=lp.diff();vol=r1.rolling(720,min_periods=600).std();W=1440
def Z(x):m=x.rolling(W,min_periods=1000).mean();d=x.rolling(W,min_periods=1000).std();return ((x-m)/d).clip(-4,4)
rat=lambda a,b,w:(a.rolling(w).sum()-b.rolling(w).sum())/(a.rolling(w).sum()+b.rolling(w).sum()+1e-9)
tb,ts=sum(B),sum(K);v=tb+ts;F={};P={}
for w in(1,4,12,24,72,168):
    F[f'ret{w}']=Z(lp.diff(w));F[f'd_all{w}']=Z(rat(tb,ts,w));L=rat(B[2]+B[3],K[2]+K[3],w);S=rat(B[0],K[0],w);F[f'd_big{w}']=Z(L);F[f'd_1m{w}']=Z(rat(B[3],K[3],w));F[f'd_small{w}']=Z(S);F[f'd_big_small{w}']=Z(L-S)
    x,y=F[f'd_all{w}'],F[f'ret{w}'];b=(x.rolling(W).cov(y)/x.rolling(W).var()).shift(1);F[f'absorb{w}']=y-b*x
    F[f'agg_lo{w}']=Z(rat(e[0],e[1],w));F[f'agg_hi{w}']=Z(rat(e[2],e[3],w));V=v.rolling(w).sum();F[f'vol{w}']=Z(np.log(V+1));F[f'share_big{w}']=Z((B[2]+B[3]+K[2]+K[3]).rolling(w).sum()/(V+1e-9))
    if w>1:H,Lw=hi.rolling(w).max(),lo.rolling(w).min();F[f'pos{w}']=((np.exp(lp)-Lw)/(H-Lw)-.5)*2;F[f'rv{w}']=Z(np.log(r1.rolling(w).std()+1e-6))
day=np.arange(n)//24;pd_=np.maximum(day-1,0);sc=np.exp(lp)*vol*24**.5
# hour close at 24:00 belongs to finished day -> still uses day-1 (conservative)
for j,k in enumerate(('dVAL','dVAH','dVPOC','dLOW','dHIGH')):F['x_'+k]=((np.exp(lp)-z['lev'][pd_,j])/sc).clip(-6,6)
for j,k in enumerate(('wVAL','wVAH','wVPOC')):F['x_'+k]=((np.exp(lp)-z['wk'][pd_,j])/sc).clip(-8,8)
hh=t.hour;dw=t.dayofweek
for k,a in(('hs',np.sin(hh/24*2*np.pi)),('hc',np.cos(hh/24*2*np.pi)),('ds',np.sin(dw/7*2*np.pi)),('dc',np.cos(dw/7*2*np.pi))):F[k]=s(a)
fu=s(z['F']) # settlement stamped at start of the hour, known by its close
P['fund24']=Z(fu.rolling(24).sum());P['fund168']=Z(fu.rolling(168).sum());oi,tt,gl=(s(z['M'][:,j]) for j in range(3))
for w in(4,24,72,168):P[f'oi{w}']=Z(np.log(oi).diff(w));P[f'oixret{w}']=(P[f'oi{w}']*F.get(f'ret{w}')).clip(-8,8)
P['top']=Z(np.log(tt));P['glob']=Z(np.log(gl));P['top_glob']=Z(np.log(tt)-np.log(gl))
A=pd.DataFrame(F).astype('float32');Bp=pd.concat([A,pd.DataFrame(P).astype('float32')],axis=1);o5=s(z['o5']);ent=o5.shift(-1);print('features',A.shape[1],Bp.shape[1])
Y={h:(np.log(ent.shift(-h)/ent)/(vol*h**.5)).clip(-5,5) for h in(8,24,72)}
if mode=='shuffle':
    g=np.random.default_rng(5);b=np.arange(n)//720;pm=g.permutation(b.max()+1);ix=np.concatenate([np.flatnonzero(b==q) for q in pm]);Y={h:pd.Series(y.to_numpy()[ix],index=t) for h,y in Y.items()}
if mode=='leak':
    A['leak']=(Y[24]+np.random.default_rng(3).normal(0,3,n)).astype('float32');Bp['leak']=A['leak']
ms=pd.date_range('2021-01-01','2026-12-01',freq='MS');Q={};t0=time.time()
for nm,XX in(('flow',A),('all',Bp)):
    M=XX.to_numpy();M0=np.nan_to_num(M)
    for h,y in Y.items():
        yv=y.to_numpy();ok=np.isfinite(yv)&(np.arange(n)>2200)&(np.isfinite(A['ret168'].to_numpy()));pr=np.full(n,np.nan);pg=pr.copy()
        for m in ms:
            tr=ok&(t<=m-pd.Timedelta(hours=73));te=(t>m)&(t<=m+pd.offsets.MonthBegin(1));tr=tr&(np.arange(n)%2==0)
            if not te.any():continue
            pr[te]=Ridge(alpha=5000.).fit(M0[tr],yv[tr]).predict(M0[te])
            pg[te]=lgb.LGBMRegressor(n_estimators=150,learning_rate=.03,max_depth=4,num_leaves=12,min_child_samples=500,subsample=.7,subsample_freq=1,colsample_bytree=.5,reg_lambda=50,random_state=1,n_jobs=6,verbose=-1).fit(M[tr],yv[tr]).predict(M[te])
        Q[f'{nm}_{h}_ridge']=pr;Q[f'{nm}_{h}_gbm']=pg
    print(nm,round(time.time()-t0),'s',flush=True)
Q=pd.DataFrame(Q,index=t);Q.to_parquet(f'pred_{mode}.parquet')
