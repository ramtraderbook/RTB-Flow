import numpy as np,pandas as pd
src=open('evalu.py').read().replace("mode=sys.argv[1]","mode='v3'").replace("'2021-01-01'","'2024-01-01'").replace("range(2021,2027)","range(2024,2027)").split("S={k:N(Q[k])")[0];exec(src)
rest=open('evalu.py').read().split("def pos(sig)")[1].split("sg=avg")[0].replace("range(2021,2027)","range(2024,2027)");exec("def pos(sig)"+rest)
k4=np.arange(n);k4=k4[t[k4].hour%4==0];r1=pd.Series(np.log(z['pc'])).diff();av=(r1.rolling(720).std()*np.sqrt(8760)).to_numpy()[idx]
def sig(nm,kind=None):
    out=[]
    for h in(8,24,72):
        a=N(Q[f'{nm}|{h}|ridge']);b=N(Q[[f'{nm}|{h}|gbm{s}' for s in range(5)]].mean(axis=1));out+=[a] if kind=='ridge' else [b] if kind=='gbm' else [a,b]
    return np.mean([o.to_numpy() for o in out],0)
def v2(full):
    v=full[k4];pc=np.full(len(v),np.nan)
    for i in range(len(v)):
        w=v[max(0,i-1080):i];w=w[np.isfinite(w)]
        if len(w)>=180 and np.isfinite(v[i]):pc[i]=(w<v[i]).mean()
    pc=pd.Series(pc,index=k4).reindex(idx).to_numpy();q=np.zeros(len(pc));c=0.
    for i,u in enumerate(pc):
        if np.isfinite(u):
            a=min(1,.2/av[i])
            if u>=.9 and c<=0:c=a
            elif u<=.1 and c>=0:c=-a
            elif (c>0 and u<.5) or (c<0 and u>.5):c=0.
        q[i]=c
    return q
P={k:v2(sig(k)) for k in('base','base_dom','dom')};X={}
for k in P:X[k]=line(k,P[k])
r25=yr>=2025
for k in P:print(k,'25-26 anual/Sharpe',np.round(st(X[k][r25])[:2],2))
g=np.random.default_rng(21)
for k in P:nu=[pnl(np.roll(P[k],g.integers(180,len(idx)-180))).mean() for _ in range(5000)];print(k,'p despl.',round((1+np.sum(np.array(nu)>=X[k].mean()))/5001,4))
d=X['base_dom']-X['base'];mo=t[idx].year.to_numpy()*12+t[idx].month.to_numpy();u=np.unique(mo);b=np.array([(d[mo==m].sum(),(mo==m).sum()) for m in u]);w=g.integers(0,len(u),(10000,len(u)));s=b[w,0].sum(1)/b[w,1].sum(1);print('DOM aporta anual %',round(d.mean()*AN/100,1),'p',(s<=0).mean(),'corr pos',round(np.corrcoef(P['base'],P['base_dom'])[0,1],2))
for k in('base','base_dom','dom'):
    for q in('ridge','gbm'):line(k+' '+q,v2(sig(k,q)))
