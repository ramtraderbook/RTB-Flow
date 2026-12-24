import sys,time;sys.argv=['model.py','real'];src=open('model.py').read().split("ms=pd.date_range")[0];exec(src)
H=pd.read_parquet('dom_hourly.parquet').reindex(range(n));H.index=t;G={};im=lambda p:(H[f'b{p}']-H[f'a{p}'])/(H[f'b{p}']+H[f'a{p}'])
def Zd(x):m=x.rolling(W,min_periods=1000).mean();d=x.rolling(W,min_periods=1000).std();return ((x-m)/d).clip(-4,4)
for p in(1,2,3,5):
    for w in(1,4,24,72):G[f'imb{p}_{w}']=Zd(im(p).rolling(w,min_periods=max(1,int(.7*w))).mean())
for q in 'ba':
    for w in(4,24):G[f'd{q}1_{w}']=Zd(np.log(H[f'{q}1']).diff(w));G[f'd{q}5_{w}']=Zd(np.log(H[f'{q}5']).diff(w))
G['depth1']=Zd(np.log(H.b1+H.a1));G['depth5']=Zd(np.log(H.b5+H.a5));G['near']=Zd((H.b1+H.a1)/(H.b5+H.a5));net=tb-ts
for w in(4,24):G[f'hit{w}']=Zd(net.rolling(w).sum()/((H.b1+H.a1).rolling(w,min_periods=int(.7*w)).mean()))
G['imb_ret']=G['imb2_24']-F['ret24'];G['imb_delta']=G['imb2_24']-F['d_all24'];Dm=pd.DataFrame(G).astype('float32');print('dom',Dm.shape[1])
sets={'base':Bp,'base_dom':pd.concat([Bp,Dm],axis=1),'dom':Dm};ms=pd.date_range('2023-07-01','2026-12-01',freq='MS');Q={};t0=time.time();first=26304+1100
for nm,XX in sets.items():
    M=XX.to_numpy();M0=np.nan_to_num(M)
    for h,y in Y.items():
        yv=y.to_numpy();ok=np.isfinite(yv)&(np.arange(n)>2200)&np.isfinite(A['ret168'].to_numpy())
        if nm=='dom':ok&=np.arange(n)>first
        pr=np.full(n,np.nan);pg=[np.full(n,np.nan) for _ in range(5)]
        for m in ms:
            tr=ok&(t<=m-pd.Timedelta(hours=73))&(np.arange(n)%2==0);te=(t>m)&(t<=m+pd.offsets.MonthBegin(1))
            if tr.sum()<1000:continue
            pr[te]=Ridge(alpha=5000.).fit(M0[tr],yv[tr]).predict(M0[te])
            for sd in range(5):pg[sd][te]=lgb.LGBMRegressor(n_estimators=150,learning_rate=.03,max_depth=4,num_leaves=12,min_child_samples=500,subsample=.7,subsample_freq=1,colsample_bytree=.5,reg_lambda=50,random_state=sd+1,n_jobs=6,verbose=-1).fit(M[tr],yv[tr]).predict(M[te])
        Q[f'{nm}|{h}|ridge']=pr
        for sd in range(5):Q[f'{nm}|{h}|gbm{sd}']=pg[sd]
    print(nm,round(time.time()-t0),'s',flush=True)
pd.DataFrame(Q,index=t).to_parquet('pred_v3.parquet')
