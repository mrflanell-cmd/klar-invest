"""Color Lab: matched historical cohorts, development-only screening, full portfolio replay."""
import os,json,threading,itertools,datetime as dt
from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor,as_completed
from statistics import mean
import numpy as np
from fastapi.responses import HTMLResponse,JSONResponse
from klar_rgg_high2 import CAPITAL,POSITION,SLOTS,RISK,RATE,SLIP,PERIODS,ENTRIES,FILTERS,BASE,order
from klar_rgg_lab import metrics
ROOT=Path(__file__).parent
COLORS=('RRR','RRG','RGR','RGG','GRR','GRG','GGR','GGG')
# 16 overlapping scenarios: unrestricted includes the high subset.
SCENARIOS=[(i,h) for i in range(8) for h in (False,True)]
CFG=list(itertools.product(ENTRIES,(1,5),(2,3,4,5),(4,6,8,10,12,15),('Stängning','TP-limit'),(20,)))
DTYPE=np.dtype([('symbol','i4'),('i','i4'),('date','i4'),('period','i1'),('color','i1'),('high','?'),('original','?'),('mask','u4'),('atr','f8')])
P=list(PERIODS)
ORD=lambda s:dt.date.fromisoformat(s).toordinal()
ISO=lambda n:dt.date.fromordinal(int(n)).isoformat()

def average(a,n,lag=0):
    a=np.asarray(a,dtype=float); z=np.r_[0,np.cumsum(a)]
    result=np.full(len(a),np.nan); end=np.arange(n+lag,len(a)+1)-lag
    result[n+lag-1:]=(z[end]-z[end-n])/n
    return result

def smooth(a):
    out=np.empty(len(a));out[0]=a[0]
    for i in range(1,len(a)):out[i]=out[i-1]+(a[i]-out[i-1])/14
    return out

def make_signals(bars,idx):
    # Raw OHLC is stored once per symbol, no forward outcomes used in features.
    dates=np.array([ORD(x['date']) for x in bars],dtype=np.int32)
    a=np.array([[x[k] for k in ('open','high','low','close')] for x in bars],dtype=float)
    if len(a)<226:return dates,a,np.empty(0,dtype=DTYPE)
    if not np.all(np.diff(dates)>0):raise ValueError('Datum ej strikt stigande')
    o,h,l,c=a.T; v=np.array([x.get('volume',np.nan) if x.get('volume') is not None else np.nan for x in bars],float)
    prev=np.r_[c[0],c[:-1]]; tr=np.maximum.reduce([h-l,abs(h-prev),abs(l-prev)]);atr=smooth(tr)
    u=smooth(np.maximum(0,c-prev));d=smooth(np.maximum(0,prev-c));rsi=np.divide(100*u,u+d,out=np.full(len(c),50.),where=(u+d)>0)
    s20=average(c,20);s50=average(c,50);s200=average(c,200);p20=average(c,20,5);p50=average(c,50,5)
    validv=np.isfinite(v); vv=np.nan_to_num(v,nan=0.); pv=average(vv,20,1); good=(average(validv,20,1)==1)&validv&(pv>0)
    rv=np.divide(vv,pv,out=np.zeros(len(v)),where=good)
    # Match the old engine's volume condition and liquidity average.
    denom=average(validv,20); liquidity=np.divide(average(c*vv,20),denom,out=np.zeros(len(v)),where=denom>0)
    flags={8:c>s20,10:c>s50,11:c>s200,12:s20>s50,14:s50>p50,13:s20>p20,17:(rsi>=45)&(rsi<=65),18:rsi>np.r_[rsi[0],rsi[:-1]],16:rsi<50,21:(atr/c>=.01)&(atr/c<.03),22:(atr/c>=.03)&(atr/c<=.06),29:good&(rv>=1),28:good&(rv>=1.5),36:good&(liquidity>=2_000_000)}
    mask=np.zeros(len(c),np.uint32)
    for f,(_,needed) in enumerate(FILTERS):
        ok=np.ones(len(c),bool)
        for k in needed:ok &= flags[k]
        mask |= ok.astype(np.uint32)<<f
    i=np.arange(199,len(c)-26)
    good=(c[i]>=10)&(c[i]<=250)&(c[i]!=o[i])&(c[i-1]!=o[i-1])&(c[i-2]!=o[i-2])
    i=i[good]; color=((c[i-2]>o[i-2])*4+(c[i-1]>o[i-1])*2+(c[i]>o[i])).astype('i1')
    high=c[i]>h[i-2]
    original=(color==3)&(o[i-1]<c[i-2])&(c[i-1]>c[i-2])&(c[i-1]<=o[i-2])&(c[i]>o[i-2])&high
    period=np.full(len(i),-1,dtype='i1')
    for p,(start,end) in enumerate(PERIODS.values()):
        period[(dates[i]>=ORD(start))&(dates[i+26]<ORD(end))]=p
    keep=period>=0; i=i[keep];r=np.empty(len(i),dtype=DTYPE)
    r['symbol']=idx;r['i']=i;r['date']=dates[i];r['period']=period[keep];r['color']=color[keep];r['high']=high[keep];r['original']=original[keep];r['mask']=mask[i];r['atr']=atr[i]
    return dates,a,r

def row(r,raw,symbols):
    sid=int(r['symbol']);i=int(r['i']); dates,a=raw[sid]
    return dict(symbol=symbols[sid],date=ISO(r['date']),a=a[i-2].tolist(),b=a[i-1].tolist(),c=a[i].tolist(),atr=float(r['atr']),future=[[ISO(d),*v.tolist()] for d,v in zip(dates[i+1:i+27],a[i+1:i+27])])

def sample_arrays(s,raw):
    a=np.array([raw[int(r['symbol'])][1][int(r['i'])-2:int(r['i'])+27] for r in s])
    o1=a[:,0,0];c1=a[:,0,3];c2=a[:,1,3];o3=a[:,2,0];l3=a[:,2,2];c3=a[:,2,3];atr=s['atr']
    limits=np.stack([(o1+c1)/2,o1,c2,o3,l3,c3,c3-.5*atr,c3-atr])
    return limits,a[:,3:,:]

def sample_pnl(cfg,limits,fs):
    en,wait,stop,tp,mode,hold=cfg;lm=limits[ENTRIES.index(en)]; valid=(lm>=10)&(lm<=250)
    qty=np.floor(np.minimum(POSITION/np.maximum(lm,1e-10),RISK/np.maximum(lm*stop/100,1e-10)))
    hits=(fs[:,:wait,0]<=lm[:,None])|(fs[:,:wait,2]<lm[:,None])
    filled=valid&(qty>0)&hits.any(axis=1);j=hits.argmax(axis=1); ix=np.arange(len(lm))
    fill=np.minimum(lm,fs[ix,j,0]); sl=fill*(1-stop/100);target=fill*(1+tp/100)
    k=j[:,None]+np.arange(hold)[None,:]; timeline=fs[ix[:,None],k]
    limit=(mode=='TP-limit')&((timeline[:,:,0]>=target[:,None])|(timeline[:,:,1]>target[:,None]))&(np.arange(hold)[None,:]>0)
    closing=(timeline[:,:,3]<=sl[:,None])|((mode=='Stängning')&(timeline[:,:,3]>=target[:,None]))
    trigger=limit|closing;trigger[:,-1]=True
    at=trigger.argmax(axis=1);end=j+at;islimit=limit[ix,at]
    exitp=np.where(islimit,np.maximum(fs[ix,end,0],target),fs[ix,end+1,0]*(1-SLIP))
    paid=qty*fill;got=qty*exitp
    pnl=got-paid-np.maximum(1,paid*RATE)-np.maximum(1,got*RATE)
    return np.where(filled,pnl,np.nan)

def scenario_mask(rs,color,high):return (rs['color']==color)&(~np.bool_(high)|rs['high'])

def screen(dev,raw,progress):
    # Stable random sample, only from development, per scenario. No validation outcomes available.
    rng=np.random.default_rng(20261217); samples=[];sizes={}
    for color,high in SCENARIOS:
        ix=np.flatnonzero(scenario_mask(dev,color,high)); n=min(384,len(ix));chosen=rng.choice(ix,n,replace=False) if n else []
        samples.append(dev[chosen] if n else dev[:0]);sizes[COLORS[color]+(' High' if high else ' Alla')]=n
    merged=np.concatenate(samples);limits,fs=sample_arrays(merged,raw)
    groups=[];offset=0
    for s in samples:
        n=len(s); fm=((s['mask'][None,:]>>np.arange(len(FILTERS),dtype=np.uint32)[:,None])&1).astype(bool)
        groups.append((slice(offset,offset+n),fm));offset+=n
    scores=[[] for _ in SCENARIOS]
    for ci,cfg in enumerate(CFG):
        pnl=sample_pnl(cfg,limits,fs)
        for si,(sl,fm) in enumerate(groups):
            p=pnl[sl]; good=np.isfinite(p); v=np.nan_to_num(p,nan=0.0)
            n=(fm&good).sum(axis=1); w=(fm&(v>0)).sum(axis=1); losses=(fm&(v<0)).sum(axis=1)
            net=(fm*v).sum(axis=1); gl=-(fm*np.minimum(v,0)).sum(axis=1)
            for f in np.flatnonzero((n>=15)&(net>0)&(losses>0)):
                scores[si].append((ci,int(f),float(net[f]),float(w[f]/n[f]),float(gl[f]/losses[f]),float(net[f]/np.sqrt(n[f]))))
        if ci%8==0:progress('Utveckling: urval på stickprov',ci,len(CFG))
    out=[]
    for score in scores:
        keys={(CFG.index(BASE),0)}
        for fn in (lambda x:x[2],lambda x:x[3],lambda x:-x[4],lambda x:x[5]):
            keys.update((x[0],x[1]) for x in sorted(score,key=fn,reverse=True)[:3])
        out.append(sorted(keys))
    return out,sizes

def portfolio(rs,cfg,f,raw,symbols,slip=SLIP,details=False):
    # Eligibility and order priority are fixed at signal close. Only six orders can reserve cash.
    rs=rs[((rs['mask']>>f)&1)!=0]; pending=[]; cash=CAPITAL;closed=[];skips=0;orders=0
    def settle(through):
        nonlocal pending,cash
        due=[t for t in pending if t['end']<=through];pending=[t for t in pending if t['end']>through]
        for t in sorted(due,key=lambda t:(t['end'],t['symbol'])):
            cash+=t['reserved']+t.get('pnl',0)
            if t['filled']:closed.append(t)
    en,wait,stop,tp,mode,hold=cfg;ei=ENTRIES.index(en)
    # A day with all slots occupied needn't simulate impossible orders.
    dates,starts=np.unique(rs['date'],return_index=True);ends=np.r_[starts[1:],len(rs)]
    for date,start,end in zip(dates,starts,ends):
        settle(ISO(date))
        for k in range(start,end):
            if len(pending)>=SLOTS:
                skips+=end-k;break
            r=rs[k];sid=int(r['symbol']);sym=symbols[sid]
            if any(t['symbol']==sym for t in pending):skips+=1;continue
            i=int(r['i']);a=raw[sid][1];a1,b,c=a[i-2:i+1]
            lm=((a1[0]+a1[3])/2,a1[0],b[3],c[0],c[2],c[3],c[3]-.5*r['atr'],c[3]-r['atr'])[ei]
            if not 10<=lm<=250:continue
            qty=int(min(POSITION/lm,RISK/(lm*stop/100)));reserved=qty*lm+max(1,qty*lm*RATE)
            if qty<=0:continue
            if cash<reserved:skips+=1;continue
            t=order(row(r,raw,symbols),cfg,slip=slip,mark=True)
            if not t:continue
            pending.append(t);cash-=t['reserved'];orders+=1
    settle('9999-12-31')
    changes=defaultdict(float);realized=defaultdict(float)
    for t in closed:
        prior=0
        for day,value in t.pop('marks'):
            changes[day]+=value-prior;prior=value
        realized[t['end']]+=t['pnl']
    def dd(ch):
        e=peak=CAPITAL;d=0;curve=[]
        for day in sorted(ch):
            e+=ch[day];peak=max(peak,e);d=max(d,peak-e);curve.append([day,round(e,2)])
        return round(d,2),curve
    draw,curve=dd(changes);rdd,_=dd(realized)
    m=metrics(closed,orders,draw);m.update(realized_dd=rdd,mark_dd=draw,skipped=int(skips))
    if details:m.update(trades=closed,equity=curve)
    return m

def research(rs,raw,symbols,progress):
    rs=rs[np.lexsort((rs['symbol'],rs['date']))];parts={p:rs[rs['period']==i] for i,p in enumerate(P)}
    dev=parts['dev'];keys,sizes=screen(dev,raw,progress);total=sum(len(k) for k in keys);done=0;out=[]
    for si,(color,high) in enumerate(SCENARIOS):
        groups={p:a[scenario_mask(a,color,high)] for p,a in parts.items()}; candidates=[]
        for ci,f in keys[si]:
            cfg=CFG[ci];m=portfolio(groups['dev'],cfg,f,raw,symbols);candidates.append((ci,f,m));done+=1
            progress('Utveckling: full portfölj',done,total)
        valid=[x for x in candidates if x[2]['n']>=30 and x[2]['losses'] and x[2]['net']>0]
        picked={(CFG.index(BASE),0):['Fast referens']}
        for label,fn in [('Högsta netto',lambda x:x[2]['net']),('Högsta träff',lambda x:x[2]['winrate']),('Bäst netto/DD',lambda x:x[2]['net']/max(1,x[2]['dd'])),('Minsta snittförlust',lambda x:-x[2]['avgloss'])]:
            if valid:
                ci,f,_=max(valid,key=fn);picked.setdefault((ci,f),[]).append(label)
        out.append(dict(color=COLORS[color],high=high,signals={p:len(a) for p,a in groups.items()},picks=[dict(config=CFG[ci],f=f,name=' / '.join(names)) for (ci,f),names in picked.items()]))
    # No final candidate uses control-period outcomes for selection.
    count=sum(len(g['picks']) for g in out)+1;done=0
    for g in out:
        color=COLORS.index(g['color']);groups={p:a[scenario_mask(a,color,g['high'])] for p,a in parts.items()}
        for r in g['picks']:
            f=r.pop('f');cfg=r['config'];r['filter']=FILTERS[f][0] if f else 'Inget extra filter'
            for p,a in groups.items():
                r[p]=portfolio(a,cfg,f,raw,symbols,details=True);r[p+'_stress']=portfolio(a,cfg,f,raw,symbols,SLIP+.003)
            done+=1;progress('Kontrollperioder',done,count)
    original={'name':'Ursprunglig RGG High med gapregel','config':BASE,'filter':'Inget extra filter'}
    for p,a in parts.items():
        original[p]=portfolio(a[a['original']],BASE,0,raw,symbols,details=True)
        original[p+'_stress']=portfolio(a[a['original']],BASE,0,raw,symbols,SLIP+.003)
    return dict(groups=out,original=original,variants=len(CFG)*len(FILTERS)*len(SCENARIOS),sample_sizes=sizes,shortlist=total,signals={p:len(a) for p,a in parts.items()},periods=PERIODS,capital=CAPITAL,position=POSITION,slots=SLOTS,fee=RATE,slippage=SLIP,validation='Retrospektiv period 2017–2021; 2025–2026 tidigare granskad. Ej framåtriktad validering.',method='384 slumpmässiga utvecklingssignaler per scenario, fast seed; 768 × 28 regler; högst 13 kandidater per scenario på alla utvecklingssignaler; därefter låsta kontroller.')

def install(app,history):
    root=Path('/tmp/klar-color-lab-v1');root.mkdir(exist_ok=True);state=root/'state.json';lock=threading.RLock();thread=None
    symbols=json.loads((ROOT/'klar-color-universe.json').read_text())
    try:job=json.loads(state.read_text())
    except (OSError,ValueError):job=dict(status='idle',phase='Klar att starta',done=[],total=len(symbols),usable=0,errors=[],signals=0)
    if job['status']=='running':job['status']='paused'
    def save():
        temp=root/'state.tmp';temp.write_text(json.dumps(job,ensure_ascii=False,allow_nan=False));temp.replace(state)
    def progress(phase,done,total):
        with lock:job.update(phase=phase,stage_done=done,stage_total=total)
    def worker():
        try:
            def fetch(sid):
                sym=symbols[sid];loader=getattr(history.__globals__.get('_history_cached'),'__wrapped__',None)
                bars=loader(sym,'SE','10y',None) if loader else history({'symbol':sym},'SE','10y')
                bars=[b for b in bars if b['date']<='2026-12-16']
                dates,a,r=make_signals(bars,sid);np.savez_compressed(root/(str(sid)+'.npz'),dates=dates,a=a,r=r)
                return len(r),len(bars)>=226
            todo=[i for i in range(len(symbols)) if i not in set(job['done'])]
            with lock:job.update(phase='Hämtar tio års data',stage_total=0)
            for k in range(0,len(todo),6):
                with lock:
                    if job['status']!='running':return
                with ThreadPoolExecutor(max_workers=6) as pool:
                    futures={pool.submit(fetch,i):i for i in todo[k:k+6]}
                    for f in as_completed(futures):
                        i=futures[f]
                        with lock:
                            try:
                                n,usable=f.result();job['signals']+=n;job['usable']+=int(usable)
                                if not usable:job['errors'].append(symbols[i]+': kort historik')
                            except Exception as e:job['errors'].append(symbols[i]+': '+str(e)[:160])
                            job['done'].append(i);save()
            with lock:
                if job['status']!='running':return
                job['phase']='Laddar signaler';save()
            raw={};allr=[]
            for i in job['done']:
                path=root/(str(i)+'.npz')
                if path.exists():
                    with np.load(path) as a:raw[i]=(a['dates'],a['a']);allr.append(a['r'])
            result=research(np.concatenate(allr),raw,symbols,progress)
            with lock:job.update(status='complete',phase='Klart',result=result);save()
        except Exception as e:
            with lock:job.update(status='error',phase='Fel',error=str(e)[:400]);save()
    @app.get('/klar-color-lab',response_class=HTMLResponse)
    def page():return (ROOT/'klar-color-lab.html').read_text()
    @app.post('/api/klar-color-lab/start')
    def start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive():return {'status':job['status']}
            if job['status']=='complete':return {'status':'complete'}
            job.update(status='running',phase='Startar',error=None);save();thread=threading.Thread(target=worker,daemon=True);thread.start()
            return {'status':'running'}
    @app.post('/api/klar-color-lab/pause')
    def pause():
        with lock:
            if job['phase']=='Hämtar tio års data':job['status']='paused';save()
            return {'status':job['status']}
    def strip(r):return {k:({a:b for a,b in v.items() if a not in ('trades','equity')} if isinstance(v,dict) else v) for k,v in r.items()}
    @app.get('/api/klar-color-lab')
    def status():
        with lock:
            info={k:v for k,v in job.items() if k not in ('done','errors','result')};info.update(done=len(job['done']),errors=len(job['errors']),error_examples=job['errors'][:20])
            if job.get('result'):
                r=job['result'];info['result']={**r,'groups':[{**g,'picks':[strip(p) for p in g['picks']]} for g in r['groups']],'original':strip(r['original'])}
            return info
    @app.get('/api/klar-color-lab/export')
    def export():
        with lock:return JSONResponse({'result':job.get('result'),'coverage':{'done':[symbols[i] for i in job['done']],'total':len(symbols),'usable':job['usable'],'errors':job['errors']}},headers={'Content-Disposition':'attachment; filename=klar-color-lab.json'})
