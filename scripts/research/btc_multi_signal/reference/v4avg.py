src=open('v3eval.py').read().split("P={k:v2(sig(k))")[0];exec(src)
def pct(full):
    v=full[k4];pc=np.full(len(v),np.nan)
    for i in range(len(v)):
        w=v[max(0,i-1080):i];w=w[np.isfinite(w)]
        if len(w)>=180 and np.isfinite(v[i]):pc[i]=(w<v[i]).mean()
    return pd.Series(pc,index=k4).reindex(idx).to_numpy()
def ps(pc,E,X_):
    q=np.zeros(len(pc));c=0.
    for i,u in enumerate(pc):
        if np.isfinite(u):
            a=min(1,.2/av[i])
            if u>=E and c<=0:c=a
            elif u<=1-E and c>=0:c=-a
            elif (c>0 and u<X_) or (c<0 and u>1-X_):c=0.
        q[i]=c
    return q
R_={}
for k in('base','base_dom'):
    pc=pct(sig(k));q=np.mean([ps(pc,E,x) for E in(.8,.85,.9,.95) for x in(.4,.5,.6)],0);R_[k]=line('PROM '+k,q);print('  25-26',np.round(st(R_[k][yr>=2025])[:2],2))
    if k=='base_dom':
        line('  costo 10',q,10.);line('  apal 2x',2*q)
