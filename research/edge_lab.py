"""Run: python research/edge_lab.py daily.csv results.csv
Input: symbol,date,open,high,low,close (daily, consistent adjustment).
Independent signal simulation, no capital or price limits.
"""
import csv, sys, itertools
from collections import defaultdict
import numpy as np
import pandas as pd

def run(path, output):
    data=pd.read_csv(path,parse_dates=['date'])
    stats=defaultdict(lambda: [0,0,0,0,0.,0.,0])
    for symbol,d in data.groupby('symbol'):
        d=d.sort_values('date').drop_duplicates('date')
        o,h,l,c=d[['open','high','low','close']].to_numpy(float).T
        dates=d.date.to_numpy()
        prev=np.r_[c[0],c[:-1]]
        tr=np.maximum(h-l,np.maximum(abs(h-prev),abs(l-prev)))
        atr={n:pd.Series(tr).ewm(alpha=1/n,adjust=False,min_periods=n).mean().to_numpy() for n in (7,14,20)}
        for i in range(20,len(c)-26):
            j=i-2
            pattern=''.join('G' if c[k]>o[k] else 'R' if c[k]<o[k] else 'D' for k in range(j,i+1))
            if 'D' in pattern: continue
            mid=(o[j]+c[j])/2
            tags=['all']
            if pattern=='RGG' and o[j+1]<c[j] and c[j+1]>c[j] and c[j+1]<=o[j] and c[i]>o[j]: tags.append('KLAR')
            if pattern=='RRG' and c[j]<o[j+1]<o[j] and c[j+1]<c[j]:
                if c[i]>mid: tags.append('RRG50')
                if c[i]>o[j]: tags.append('RRG100')
            split='validation' if pd.Timestamp(dates[i]).year>=2025 else 'discovery'
            priceband=str(np.searchsorted([1,5,10,25,50,100,250,500],c[i]))
            for tag in tags:
                for anchor in range(3):
                    k=j+anchor
                    for ename,e in [('open',o[k]),('close',c[k]),('mid',(o[k]+c[k])/2),('low',l[k]),('high',h[k])]:
                        if not np.isfinite(e) or e<=0: continue
                        for valid in (1,3,5):
                            fill=next((t for t in range(i+1,i+1+valid) if l[t]<=e),None)
                            entry=min(e,o[fill]) if fill is not None else e
                            stops=[(f'L{a+1}_low',l[j+a]) for a in range(3)]+[(f'L{a+1}_close',c[j+a]) for a in range(3)]
                            stops += [(f'L{a+1}_ATR{n}x{m}',entry-atr[n][j+a]*m) for a,n,m in itertools.product(range(3),(7,14,20),(.5,1,2))]
                            for sname,s in stops:
                                if not 0<s<entry: continue
                                for rr in (.25,.5,.75,1,1.25,1.5,1.75,2,2.5,3,4,5):
                                    key=(split,pattern,tag,priceband,anchor+1,ename,valid,sname,rr)
                                    a=stats[key];a[0]+=1
                                    if fill is None: continue
                                    a[1]+=1
                                    target=entry+rr*(entry-s)
                                    exitprice=c[fill+19]
                                    for t in range(fill,fill+20):
                                        if o[t]<=s and t>fill: exitprice=o[t];break
                                        if l[t]<=s: exitprice=s;break
                                        # On fill day, high may precede limit fill: do not credit target.
                                        if t>fill and h[t]>=target: exitprice=max(target,o[t]);break
                                    r=(exitprice-entry)/(entry-s)
                                    net=1000*(exitprice/entry-1)-2
                                    a[2]+=net>0;a[3]+=net<0;a[4]+=max(net,0);a[5]+=max(-net,0);a[6]+=r
    with open(output,'w',newline='') as f:
        w=csv.writer(f);w.writerow(['split','pattern','tag','price_band_index','entry_candle','entry_level','valid_days','stop','rr','signals','fills','wins','losses','fill_pct','win_pct','net_sek','profit_factor','mean_r'])
        for key,(n,b,win,loss,g,p,r) in stats.items():
            w.writerow([*key,n,b,win,loss,100*b/n,100*win/b if b else '',g-p,g/p if p else '',r/b if b else ''])
if __name__=='__main__':
    run(sys.argv[1],sys.argv[2])
