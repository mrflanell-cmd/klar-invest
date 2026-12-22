"""Isolated daily RGG research; never sends live orders."""
import json, math, threading, traceback, time
from pathlib import Path
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
from fastapi.responses import HTMLResponse, JSONResponse

ROOT=Path(__file__).parent
CAPITAL, POSITION, SLOTS=22000,3000,6
FEE, SLIP=.0025,.0015
PERIODS={'train':('2022-01-03','2025-01-01'),'validation':('2025-01-01','2026-01-01'),'test':('2026-01-01','2026-12-22')}
KEYS=('open','high','low','close')
BASE=('L1 Open',1,'2R',20,'close')
def fee(x):return max(1,x*FEE)
def q(v):
    return [round(float(x),4) for x in np.quantile(v,[.1,.25,.5,.75,.9])] if len(v) else None

def signals(bars,symbol):
    dates=[b['date'] for b in bars]
    if any(x>=y for x,y in zip(dates,dates[1:])):raise ValueError('Datum ej stigande')
    a=np.asarray([[b[k] for k in KEYS] for b in bars],float)
    if len(a)<20:return [],0
    if not np.isfinite(a).all() or (a<=0).any() or (a[:,2]>np.minimum(a[:,0],a[:,3])).any() or (a[:,1]<np.maximum(a[:,0],a[:,3])).any():raise ValueError('Ogiltig OHLC')
    o,h,l,c=a.T
    tr=np.maximum.reduce([h-l,abs(h-np.r_[c[0],c[:-1]]),abs(l-np.r_[c[0],c[:-1]])])
    atr=np.zeros(len(a));atr[13]=np.mean(tr[:14])
    for i in range(14,len(a)):atr[i]=(13*atr[i-1]+tr[i])/14
    out=[]; censored=0
    for i in range(19,len(a)):
        if not (10<=c[i]<=250 and c[i-2]<o[i-2] and o[i-1]<c[i-2]<c[i-1]<=o[i-2] and o[i]<c[i] and c[i]>o[i-2]):continue
        p=next((k for k,(start,end) in PERIODS.items() if start<=dates[i]<end),None)
        if p is None:continue
        # Same full follow-up for all candidates, embargo at every boundary.
        if i+65>=len(a) or dates[i+65]>=PERIODS[p][1]:censored+=1;continue
        candles=a[i-2:i+1]
        scale=atr[i]
        if scale<=0:continue
        levels={};dna={}
        for j,(op,hi,lo,cl) in enumerate(candles,1):
            for name,val in zip(('Open','High','Low','Close'),(op,hi,lo,cl)):
                levels[f'L{j} {name}']=float(val);dna[f'L{j} {name} / ATR']=(val-c[i])/scale
            levels[f'L{j} mitt']=(op+cl)/2
            levels[f'L{j} range mitt']=(hi+lo)/2
            for name,val in [('kropp',abs(cl-op)),('höjd',hi-lo),('övre veke',hi-max(op,cl)),('nedre veke',min(op,cl)-lo)]:
                dna[f'L{j} {name} / ATR']=val/scale
        for j in (1,2,3):
            for k in (1,2,3):
                if j<k:
                    for n in ('kropp','höjd'):
                        den=dna[f'L{j} {n} / ATR'];dna[f'L{k}/{j} {n}']=dna[f'L{k} {n} / ATR']/den if den else 0
        # Every cross-candle OHLC distance, normalized and known at L3.
        for j in (1,2,3):
            for k in range(j+1,4):
                for x in ('Open','High','Low','Close'):
                    for y in ('Open','High','Low','Close'):
                        dna[f'L{k} {x} – L{j} {y} / ATR']=(levels[f'L{k} {x}']-levels[f'L{j} {y}'])/scale
        top=float(max(h[:i-2]));prev=h[:i-2]
        piv=[float(h[k]) for k in range(max(1,i-254),i-3) if h[k]>=h[k-1] and h[k]>=h[k+1] and h[k]>c[i]]
        resistance=min(piv) if piv else None
        height=float(max(candles[:,1])-min(candles[:,2]))
        dna['ATR / pris']=scale/c[i];dna['historisk topp / ATR']=(top-c[i])/scale
        dna['formation / ATR']=height/scale
        levels['Konsensus']=float(np.median([levels['L1 Open'],levels['L2 Close'],levels['L3 mitt']]))
        for z in (.25,.5,.75,1,1.5):levels[f'L3 Close - {z:g} ATR']=c[i]-z*scale
        for j in (1,2,3):
            for z in (.25,.75):levels[f'L{j} kropp {z:g}']=candles[j-1,0]+z*(candles[j-1,3]-candles[j-1,0])
        out.append(dict(symbol=symbol,date=dates[i],period=p,stop=float(l[i-1]),candles=candles,levels=levels,dna=dna,atr=scale,height=height,top=top,resistance=resistance,discovery=bool(c[i]>top),fs=a[i+1:i+66],dates=dates[i+1:i+66]))
    return out,censored

def target(r,limit,kind):
    risk=limit-r['stop']
    if kind.endswith('R') and not kind.endswith('ATR'):return limit+float(kind[:-1])*risk
    if kind=='Motstånd':return r['resistance'] or limit+2*risk
    if kind=='Historisk topp':return r['top'] if r['top']>limit else limit+2*risk
    if kind=='Discovery trail':return math.inf if r['discovery'] else (r['resistance'] or limit+2*risk)
    if kind=='Trail 2ATR':return math.inf
    if kind.startswith('Dynamisk'):return limit+2*risk
    group,k=kind.rsplit(' × ',1);k=float(k)
    if group=='ATR':size=r['atr']
    elif group=='Formation' or group=='Fib':size=r['height']
    else:
        o,h,l,c=r['candles'][int(group[1])-1]
        size=abs(c-o) if group.endswith('kropp') else h-l
    return limit+k*size

def simulate(r,cfg,trace=False):
    en,wait,kind,hold,mode=cfg;lm=r['levels'][en];sl=r['stop'];fs=r['fs'];ds=r['dates']
    if not 10<=lm<=250 or not 0<sl<lm:return None
    qty=int(POSITION/lm)
    if qty<=0:return None
    res=qty*lm+fee(qty*lm)
    j=next((k for k in range(wait) if fs[k,0]<=lm or fs[k,2]<lm),None)
    t=dict(symbol=r['symbol'],signal=r['date'],end=ds[wait-1],reserved=res,filled=False,pnl=0)
    if j is None:return t
    fill=min(lm,fs[j,0]);tp=target(r,lm,kind);peak=fill; marks=[];stop=sl;dynamic=kind.startswith('Dynamisk');trail=kind=='Trail 2ATR' or (kind=='Discovery trail' and r['discovery'])
    reason='Tid';gap=False;paid=qty*fill
    # Fixed control matches existing entry lab: TP next session; close stop sells next open.
    for k in range(j,j+hold):
        op,hi,lo,cl=fs[k]
        if mode=='hard' and ((k>j and op<=stop) or lo<=stop or fill<=stop):
            px=(min(op,stop) if k>j or op<=lm else stop)*(1-SLIP);end=k;reason='SL';gap=op<stop and (k>j or op<=lm);break
        if k>j and (op>=tp or hi>tp):
            px=max(tp,op);end=k;reason='TP';break
        if mode=='close' and cl<=stop:
            end=k+1;px=fs[end,0]*(1-SLIP);gap=fs[end,0]<stop;reason='SL';break
        if k==j+hold-1:
            end=k+1;px=fs[end,0]*(1-SLIP);break
        if trace:marks.append((ds[k],qty*cl-paid-fee(paid)-fee(qty*cl)))
        # L4's geometry only after L4 close; order amendment active next session.
        if dynamic and k==0:
            width=hi-lo if kind=='Dynamisk L4 höjd' else abs(cl-op)
            tp=max(cl,lm)+max(width,r['atr']*.25)
        if trail:
            peak=max(peak,cl if k==j else hi)
            stop=max(stop,peak-2*r['atr'])
    got=qty*px;pnl=got-paid-fee(paid)-fee(got)
    if trace:marks.append((ds[end],pnl))
    return dict(t,filled=True,end=ds[end],entry_date=ds[j],entry=fill,pnl=pnl,reason=reason,gap=bool(gap),entry_gap=bool(fill<=sl),marks=marks)

def portfolio(rows,cfg,trace=False):
    cash=CAPITAL;pending=[];closed=[];blocked=invalid=missed=placed=0
    def settle(day):
        nonlocal pending,cash,missed
        due=[x for x in pending if x['end']<=day];pending=[x for x in pending if x['end']>day]
        for x in due:
            cash+=x['reserved']+x['pnl']
            if x['filled']:closed.append(x)
            else:missed+=1
    for r in rows:
        settle(r['date'])
        lm=r['levels'][cfg[0]]
        if not 10<=lm<=250 or lm<=r['stop']:invalid+=1;continue
        reserved=int(POSITION/lm)*lm+fee(int(POSITION/lm)*lm)
        if len(pending)>=SLOTS or cash<reserved or any(t['symbol']==r['symbol'] for t in pending):blocked+=1;continue
        t=simulate(r,cfg,trace)
        if t is None:invalid+=1;continue
        cash-=t['reserved'];pending.append(t);placed+=1
    settle('9999')
    net=sum(t['pnl'] for t in closed);wins=[t['pnl'] for t in closed if t['pnl']>0];losses=[t['pnl'] for t in closed if t['pnl']<0]
    changes=defaultdict(float);equity=peak=CAPITAL;dd=0
    for t in closed:
        prior=0
        for day,val in (t['marks'] if trace else [(t['end'],t['pnl'])]):
            changes[day]+=val-prior;prior=val
    for day in sorted(changes):
        equity+=changes[day];peak=max(peak,equity);dd=max(dd,peak-equity)
    assert placed==len(closed)+missed and len(rows)==placed+blocked+invalid and abs(cash-CAPITAL-net)<1e-5
    return dict(signals=len(rows),orders=placed,filled=len(closed),missed=missed,blocked=blocked,invalid=invalid,net=round(net,2),net_per_signal=round(net/max(1,len(rows)),3),pf=round(sum(wins)/-sum(losses),3) if losses else None,winrate=round(100*len(wins)/len(closed),2) if closed else None,fillrate=round(100*len(closed)/placed,2) if placed else None,dd=round(dd,2),tp=sum(t['reason']=='TP' for t in closed),gap=sum(t['gap'] for t in closed),entry_gap=sum(t['entry_gap'] for t in closed))

def excursions(r,en='L1 Open'):
    lm=r['levels'][en];sl=r['stop'];fs=r['fs']
    if not 10<=lm<=250 or lm<=sl or not(fs[0,0]<=lm or fs[0,2]<lm):return None
    fill=min(lm,fs[0,0]);risk=lm-sl
    # Use planned R, actual fill; conservative entry-session high ignored.
    best=0;worst=0;out={};stopped=False
    for k,(op,hi,lo,cl) in enumerate(fs[:60]):
        if not stopped:
            worst=min(worst,(lo-fill)/risk)
            if k>0:best=max(best,(hi-fill)/risk)
            if cl<=sl:
                stopped=True
                worst=min(worst,(fs[k+1,0]-fill)/risk)
        if k+1 in (5,10,20,60):out[k+1]=(best,worst)
    return out

def analyze(rows,progress=lambda *x:None):
    cohorts={p:sorted([r for r in rows if r['period']==p],key=lambda r:(r['date'],r['symbol'])) for p in PERIODS}
    if min(map(len,cohorts.values()))<30:raise ValueError('Färre än 30 signaler i minst en period')
    train=cohorts['train']
    entries=[(e,w,'2R',20,'close') for e in train[0]['levels'] for w in (1,5)]
    # Coarse, preregistered search: entries first, then exits on at most two entries.
    stats=[]
    for i,cfg in enumerate(entries):
        stats.append((cfg,portfolio(train,cfg)));progress('Entry – utvecklingsperiod',i+1,len(entries))
    ranked=sorted([x for x in stats if x[1]['filled']>=30],key=lambda x:x[1]['net_per_signal'],reverse=True)
    chosen=[BASE[:2]]
    for cfg,m in ranked:
        if cfg[:2] not in chosen:chosen.append(cfg[:2]);break
    targets=[f'{r:g}R' for r in (.5,1,1.5,2,2.5,3)]
    targets += [f'{s} × {v:g}' for s in ['L1 kropp','L2 kropp','L3 kropp','L1 höjd','L2 höjd','L3 höjd','Formation','ATR'] for v in (.5,1,2)]
    targets += ['Fib × 0.618','Fib × 1.618','Motstånd','Historisk topp','Discovery trail','Trail 2ATR','Dynamisk L4 höjd','Dynamisk L4 kropp']
    configs=list(dict.fromkeys([BASE]+[(e,w,t,20,'close') for e,w in chosen for t in targets if w==1 or not t.startswith('Dynamisk')]+[(e,w,'2R',hold,'close') for e,w in chosen for hold in (5,10,60)]+[(e,w,'2R',20,'hard') for e,w in chosen]))
    candidates=[]
    for i,cfg in enumerate(configs):
        m=portfolio(train,cfg)
        candidates.append((cfg,m));progress('TP – utvecklingsperiod',i+1,len(configs))
    best=sorted([x for x in candidates if x[1]['filled']>=30 and x[1]['net']>0],key=lambda x:x[1]['net_per_signal'],reverse=True)[:5]
    shortlist=list(dict.fromkeys([BASE]+[x[0] for x in best]+[(BASE[0],1,'2R',20,'hard'),(BASE[0],1,'Dynamisk L4 höjd',20,'close'),(BASE[0],1,'Dynamisk L4 kropp',20,'close')]))
    # Validation is a gate, not a second optimization; frozen winner before test.
    winner=min([x for x in best if x[1]['net_per_signal']>=best[0][1]['net_per_signal']*.95],key=lambda x:(x[0][0]!='L1 Open',x[0][1]!=1,x[0][2]!='2R',x[0][3]!=20,x[0][4]!='close',-x[1]['net_per_signal']))[0] if best else None
    validation=portfolio(cohorts['validation'],winner,True) if winner else None
    passed=bool(validation and validation['filled']>=30 and validation['net']>0 and (validation['pf'] or 0)>1)
    report=[]
    for cfg in shortlist:
        report.append(dict(rule=cfg,**{p:portfolio(rs,cfg,True) for p,rs in cohorts.items()}))
    diagnostics={}
    for p,rs in cohorts.items():
        ex=[(r,excursions(r)) for r in rs];ex=[(r,e) for r,e in ex if e is not None]
        ds={}
        for name in rs[0]['levels']:
            vals=[(r['levels'][name]-r['fs'][0,2])/r['atr'] for r in rs]
            ds[name]=dict(distance_atr=q(vals),reach_pct=round(100*sum(r['fs'][0,2]<=r['levels'][name] for r in rs)/len(rs),2))
        hz={}
        for h in (5,10,20,60):
            mfe=[e[h][0] for r,e in ex];mae=[e[h][1] for r,e in ex]
            hz[str(h)]=dict(n=len(mfe),mfe=q(mfe),mae=q(mae),reach={str(k):round(100*sum(x>=k for x in mfe)/len(mfe),2) if mfe else None for k in (.5,1,1.5,2,2.5,3)})
        # Descriptive correlations, not a trading rule. No holdout model selection.
        y=[e[20][0] for r,e in ex]; corr=[]
        for name in rs[0]['dna']:
            x=[r['dna'][name] for r,e in ex]
            value=float(np.corrcoef(x,y)[0,1]) if len(x)>2 and np.std(x)>0 and np.std(y)>0 else None
            if value is not None and math.isfinite(value):corr.append(dict(feature=name,correlation=round(value,4)))
        diagnostics[p]=dict(signals=len(rs),price_discovery=int(sum(r['discovery'] for r in rs)),dip=ds,excursions=hz,dna_correlations=corr)
    return dict(periods=PERIODS,base=BASE,selected=winner,validation_pass=passed,results=report,entry_train=[dict(rule=cfg,**m) for cfg,m in stats],target_train=[dict(rule=cfg,**m) for cfg,m in candidates],diagnostics=diagnostics,method='Retrospektiv holdout 2026 (tidigare data kan ha granskats). Gemensam 65-dagars uppföljning inom period, 3000 kr (heltal), 6 reserverade positioner, 22000 kapital. Courtage 0,25% min 1 kr, 0,15% exit-slippage vid marknadsorder. TP först följande session efter köp; stängnings-SL nästa öppning, hard-SL separat; båda träffas samma dag: SL först i hard-modell. MFE ignorerar köpdagens high, stopp mäts enligt stängnings-SL. Historiska toppar endast inom hämtad historik, inte säkert ATH. Nuvarande symboluniversum, survivorship bias, saknade handelsdagar, ej orderbok. Vinnaren låses på train, validation gate, test endast rapport. Drawdown för shortlist = daglig mark-to-market, för urval realiserad. Kvantiler 10,25,50,75,90%.')

def selftest():
    from datetime import date,timedelta
    bars=[dict(date=str(date(2024,1,1)+timedelta(days=k)),open=100,high=101,low=99,close=100) for k in range(100)]
    bars[20].update(open=100,high=101,low=94,close=95)
    bars[21].update(open=94,high=99,low=93,close=98)
    bars[22].update(open=98,high=104,low=97,close=103)
    bars[23].update(open=101,high=115,low=99,close=103)
    r=signals(bars,'T')[0][0]
    assert r['levels']['L1 Open']==100 and r['stop']==93 and r['levels']['L3 Close']==103
    r2=signals([dict(b, high=130) if k==23 else b for k,b in enumerate(bars)],'T')[0][0]
    assert r['levels']==r2['levels'] and r['dna']==r2['dna']
    t=simulate(r,BASE,True);assert t['filled'] and t['reason']!='TP' # buy day high not credited
    r['fs'][1]=[105,116,92,95]
    assert simulate(r,BASE)['reason']=='TP'
    assert simulate(r,('L1 Open',1,'2R',20,'hard'))['reason']=='SL'
    r['fs'][0]=[105,106,100,103]
    assert not simulate(r,BASE)['filled']
    r['fs'][0]=[99,105,98,101]
    r['fs'][1]=[99,100,90,92]
    r['fs'][2]=[88,90,87,89]
    t=simulate(r,BASE);assert t['gap'] and t['pnl']<0
    m=portfolio([dict(r,symbol=str(i)) for i in range(7)],BASE,True)
    assert m['filled']==6 and m['blocked']==1 and m['dd']>0
    return 'Chronology, fill, gaps, ambiguous hard stop, slots and drawdown passed'

def install(app,history):
    root=Path('/tmp/klar-golden-formula-v1');root.mkdir(exist_ok=True)
    state=root/'status.json';lock=threading.RLock()
    symbols=sorted(set(json.loads((ROOT/'klar-color-universe.json').read_text())))
    try:job=json.loads(state.read_text())
    except (OSError,ValueError):
        try:
            frozen=json.loads((ROOT/'klar-golden-report-2026-12-22.json').read_text())
            job=dict(status='complete',phase='Arkiverat 2026-12-22',done=frozen['universe'],total=frozen['universe'],usable=len(frozen['coverage']),errors_count=len(frozen['errors']),censored=frozen['censored'],signals=2561,result=frozen)
        except (OSError,ValueError):job={'status':'idle','done':0,'total':len(symbols)}
    if job.get('status')=='running':job['status']='interrupted'
    def save():
        tmp=root/'state.tmp';tmp.write_text(json.dumps(job,ensure_ascii=False,allow_nan=False));tmp.replace(state)
    def progress(phase,done,total):
        with lock:job.update(phase=phase,phase_done=done,phase_total=total)
        if done==total or done%20==0:print('GOLDEN_PROGRESS',phase,done,total,flush=True)
    def worker():
        rows=[];coverage=[];errors=[];censored=0
        try:
            print('GOLDEN_SELFTEST',selftest(),flush=True)
            loader=getattr(history.__globals__.get('_history_cached'),'__wrapped__',None)
            def fetch(sym):
                path=root/(sym+'.json')
                if path.exists():bars=json.loads(path.read_text())
                else:
                    bars=loader(sym,'SE','5y',None) if loader else history({'symbol':sym},'SE','5y')
                    path.write_text(json.dumps(bars,allow_nan=False))
                bars=[x for x in bars if x['date']<'2026-12-22']
                rr,cc=signals(bars,sym)
                if len(bars)<20:raise ValueError('Färre än 20 bars')
                return rr,cc,dict(symbol=sym,bars=len(bars),first=bars[0]['date'],last=bars[-1]['date'])
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures={pool.submit(fetch,s):s for s in symbols}
                for f in as_completed(futures):
                    # Symbol attached to future for proper error reporting below.
                    try:
                        rr,cc,cv=f.result();rows.extend(rr);censored+=cc;coverage.append(cv)
                    except Exception as e:errors.append(futures[f]+': '+str(e)[:160])
                    with lock:
                        job.update(done=len(coverage)+len(errors),usable=len(coverage),errors_count=len(errors),signals=len(rows),censored=censored)
                        if job['done']%25==0:save();print('GOLDEN_FETCH',job['done'],len(symbols),len(rows),flush=True)
            result=analyze(rows,progress)
            result.update(coverage=coverage,errors=errors,censored=censored,universe=len(symbols),settings=dict(capital=CAPITAL,position=POSITION,slots=SLOTS,fee=FEE,slip=SLIP))
            with lock:job.update(status='complete',phase='Klar',result=result); save()
            print('GOLDEN_COMPLETE',json.dumps({'selected':result['selected'],'validation_pass':result['validation_pass'],'results':result['results'],'usable':len(coverage),'signals':len(rows)},ensure_ascii=False),flush=True)
        except Exception as e:
            traceback.print_exc()
            with lock:job.update(status='error',error=str(e));save()
    @app.get('/klar-golden-formula',response_class=HTMLResponse)
    def page():return (ROOT/'klar-golden-formula.html').read_text()
    @app.get('/api/klar-golden-formula')
    def status():
        with lock:return JSONResponse(job)
    @app.post('/api/klar-golden-formula')
    def start():
        with lock:
            if job['status']=='running':return {'status':'running'}
            job.clear();job.update(status='running',phase='Hämtar OHLC',done=0,total=len(symbols));save()
            threading.Thread(target=worker,daemon=True).start()
            return {'status':'running'}
