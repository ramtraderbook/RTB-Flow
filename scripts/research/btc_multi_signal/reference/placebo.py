import json,sys
src=open('v3.py').read().split("sets={'base'")[0];exec(src)
Dm0=Dm;ms=pd.date_range('2023-07-01','2026-12-01',freq='MS')
def fit(XX):
    M=XX.to_numpy();M0=np.nan_to_num(M);out={}
    for h_,y in Y.items():
        yv=y.to_numpy();ok=np.isfinite(yv)&(np.arange(n)>2200)&np.isfinite(A['ret168'].to_numpy());pr=np.full(n,np.nan);pg=pr.copy()
        for m in ms:
            tr=ok&(t<=m-pd.Timedelta(hours=73))&(np.arange(n)%2==0);te=(t>m)&(t<=m+pd.offsets.MonthBegin(1))
            pr[te]=Ridge(alpha=5000.).fit(M0[tr],yv[tr]).predict(M0[te])
            pg[te]=lgb.LGBMRegressor(n_estimators=150,learning_rate=.03,max_depth=4,num_leaves=12,min_child_samples=500,subsample=.7,subsample_freq=1,colsample_bytree=.5,reg_lambda=50,random_state=1,n_jobs=6,verbose=-1).fit(M[tr],yv[tr]).predict(M[te])
        out[f'x|{h_}|ridge']=pr;out[f'x|{h_}|gbm0']=pg
    return pd.DataFrame(out,index=t)
Bp_,n_,t_=Bp,n,t
ev=open('v4avg.py').read().split("R_={}")[0].split("exec(src)",1)
s2=open('v3eval.py').read().split("P={k:v2(sig(k))")[0];ns={};exec(s2,ns);exec(ev[1],ns)
def score(Q1):
    full=np.mean([ns['N'](Q1[c]).to_numpy() for c in Q1],0);pc=ns['pct'](full);S=[ns['ps'](pc,E,x) for E in(.8,.85,.9,.95) for x in(.4,.5,.6)];yr=ns['yr'];f=lambda q:(lambda x:[ns['st'](x)[0],ns['st'](x)[1],ns['st'](x[yr>=2025])[0]])(ns['pnl'](q));return f(np.mean(S,0)),f(S[7])
def rec(k,r):open('placebo.jsonl','a').write(json.dumps(dict(k=k,avg=r[0],prim=r[1]))+'\n');print(k,np.round(r,2).tolist(),flush=True)
open('placebo.jsonl','w').close();rec('base',score(fit(Bp)));rec('real',score(fit(pd.concat([Bp,Dm0],axis=1))))
g=np.random.default_rng(77);a0=26304;L=n-a0;v=Dm0.to_numpy()
for i in range(60):
    k=int(g.integers(30,L//24-30))*24;w=v.copy();w[a0:]=np.roll(v[a0:],k,axis=0);rec(f's{k//24}',score(fit(pd.concat([Bp,pd.DataFrame(w,index=t,columns=Dm0.columns)],axis=1))))
