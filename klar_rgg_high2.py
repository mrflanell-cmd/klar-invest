"""RGG High 2.0: separate research engine, no orders or changes to V1."""
import itertools, json, math, threading, os
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean
from fastapi.responses import HTMLResponse, JSONResponse
from klar_rgg_lab import signals, metrics, FILTER_NAMES

CAPITAL, POSITION, SLOTS, RISK = 22000, 3000, 6, 150
RATE, SLIP = .0025, .0015
# Historical validation ends before the original five-year sample started.
PERIODS = {'retrospective':('2017-01-01','2021-12-01'),
           'dev':('2022-10-03','2025-01-01'),
           'seen':('2025-01-01','2026-12-16')}
ENTRIES = ('L1 mitt','L1 Open','L2 Close','L3 Open','L3 Low','L3 Close','L3 Close − 0,5 ATR','L3 Close − 1 ATR')
FILTERS = [
 ('High utan tillägg',()), ('Över SMA20',(8,)), ('Över SMA50',(10,)), ('Över SMA200',(11,)),
 ('SMA20 över SMA50',(12,)), ('SMA50 stigande',(14,)), ('SMA20 stigande',(13,)),
 ('RSI 45–65',(17,)), ('RSI stiger',(18,)), ('RSI under 50',(16,)),
 ('ATR 1–3 %',(21,)), ('ATR 3–6 %',(22,)), ('Volym ≥ snitt',(29,)), ('Volym ≥ 1,5x',(28,)),
 ('SMA20 + SMA50',(8,10)), ('SMA50 + SMA200',(10,11)), ('SMA20/50/200',(8,10,11)),
 ('SMA50 stigande + RSI 45–65',(14,17)), ('SMA50 stigande + ATR 1–3 %',(14,21)),
 ('SMA50 stigande + volym ≥ snitt',(14,29)), ('Över SMA200 + RSI 45–65',(11,17)),
 ('Över SMA200 + ATR 1–3 %',(11,21)), ('Över SMA200 + volym ≥ snitt',(11,29)),
 ('RSI 45–65 + volym ≥ snitt',(17,29)), ('ATR 1–3 % + volym ≥ snitt',(21,29)),
 ('SMA50 stigande + RSI + volym',(14,17,29)), ('SMA20/50/200 + ATR + volym',(8,10,11,21,29)),
 ('Över SMA50 + likviditet 2 Mkr',(10,36))]
BASE=('L1 mitt',1,5,15,'Stängning',20)

def fee(v,model):
    # Previous engine already used max(1, 0.25%); no invented difference.
    return max(1,v*RATE)

def order(row,cfg,model='mini',slip=SLIP,mark=False):
    en,wait,stop,tp,mode,hold=cfg
    a,b,c=row['a'],row['b'],row['c']; fs=row['future']; atr=row['atr']
    lm=dict(zip(ENTRIES,((a[0]+a[3])/2,a[0],b[3],c[0],c[2],c[3],c[3]-.5*atr,c[3]-atr)))[en]
    if not 10<=lm<=250:return None
    qty=int(min(POSITION/lm,RISK/(lm*stop/100)))
    if not qty:return None
    reserved=qty*lm+fee(qty*lm,model)
    j=next((k for k,x in enumerate(fs[:wait]) if x[1]<=lm or x[3]<lm),None)
    t=dict(date=row['date'],symbol=row['symbol'],reserved=reserved,filled=j is not None)
    if j is None:return dict(t,end=fs[wait-1][0])
    fill=min(lm,fs[j][1]); sl=fill*(1-stop/100); target=fill*(1+tp/100)
    for k in range(j,j+hold):
        date,op,hi,lo,cl=fs[k]
        if k>j and mode=='TP-limit' and (op>=target or hi>target):
            end=k; exit_price=max(op,target); reason='TP-limit';break
        if cl<=sl or (mode=='Stängning' and cl>=target) or k==j+hold-1:
            end=k+1; exit_price=fs[end][1]*(1-slip)
            reason='SL stängning' if cl<=sl else 'TP stängning' if mode=='Stängning' and cl>=target else 'Tid';break
    paid=qty*fill; got=qty*exit_price
    pnl=got-paid-fee(paid,model)-fee(got,model)
    t.update(end=fs[end][0],pnl=pnl,reason=reason,days=end-j+1,gap=reason=='SL stängning' and fs[end][1]<sl,
             qty=qty,fill=fill,limit=lm,stop=sl,target=target,exit=exit_price,entry_date=fs[j][0])
    if mark:
        t['marks']=[(fs[k][0],qty*fs[k][4]-paid-fee(paid,model)-fee(qty*fs[k][4],model)) for k in range(j,end)]+[(fs[end][0],pnl)]
    return t

def partition(bars,symbol,exchange):
    # All features from past/closed signal bars; the full exit horizon must stay inside its sample.
    for r in signals(bars,symbol,exchange):
        if 3 not in r['filters']:continue
        for period,(start,end) in PERIODS.items():
            if start<=r['date'] and r['future'][-1][0]<end:
                r['period']=period;yield r;break

def allowed(row,f):return all(x in row['filters'] for x in FILTERS[f][1])

def portfolio(rows,cfg,f,model='mini',slip=SLIP,details=False):
    pending=[]; cash=CAPITAL; closed=[]; skips=0; orders=0
    def settle(through):
        nonlocal pending,cash
        due=[t for t in pending if t['end']<=through]
        pending=[t for t in pending if t['end']>through]
        for t in sorted(due,key=lambda t:(t['end'],t['symbol'])):
            cash+=t['reserved']+t.get('pnl',0)
            if t['filled']:closed.append(t)
    for r in rows:
        if not allowed(r,f):continue
        settle(r['date'])
        t=order(r,cfg,model,slip,True)
        if t is None:continue
        if len(pending)>=SLOTS or cash<t['reserved'] or any(p['symbol']==r['symbol'] for p in pending):
            skips+=1;continue
        pending.append(t);cash-=t['reserved'];orders+=1
    settle('9999-12-31')
    changes=defaultdict(float); realized=defaultdict(float)
    for t in closed:
        prior=0
        for date,value in t.pop('marks'):
            changes[date]+=value-prior;prior=value
        realized[t['end']]+=t['pnl']
    def drawdown(changes):
        equity=peak=CAPITAL; dd=0; curve=[]
        for date in sorted(changes):
            equity+=changes[date];peak=max(peak,equity);dd=max(dd,peak-equity);curve.append([date,round(equity,2)])
        return round(dd,2),curve
    dd,curve=drawdown(changes); rdd,_=drawdown(realized)
    m=metrics(closed,orders,dd);m.update(realized_dd=rdd,skipped=skips,mark_dd=dd)
    if details:m.update(trades=closed,equity=curve)
    return m

def research(rows,progress):
    groups={p:sorted([r for r in rows if r['period']==p],key=lambda r:(r['date'],r['symbol'])) for p in PERIODS}
    dev=groups['dev']
    if not dev:raise ValueError('Ingen utvecklingshistorik')
    cfgs=list(itertools.product(ENTRIES,(1,5),(2,3,4,5),(4,6,8,10,12,15),('Stängning','TP-limit'),(20,)))
    # Full entry/exit search, simultaneously evaluate every filter on development ONLY.
    # Cache filled outcome once per config, use filter membership for independent pre-screen.
    scores=[]
    sets=[[i for i,r in enumerate(dev) if allowed(r,f)] for f in range(len(FILTERS))]
    for j,cfg in enumerate(cfgs):
        fills=[order(r,cfg) for r in dev]
        for f,indices in enumerate(sets):
            trades=[fills[i] for i in indices if fills[i] and fills[i]['filled']]
            if len(trades)<30:continue
            p=[t['pnl'] for t in trades]; wins=sum(x>0 for x in p); losses=[-x for x in p if x<0]; net=sum(p)
            if net>0 and losses:
                scores.append((cfg,f,net,wins/len(p),mean(losses),net/math.sqrt(len(p)),wins))
        if j%8==0:progress('Utveckling: kombinationer',j,len(cfgs))
    # Diverse shortlist; all selection remains on dev, then full capital-constrained replay.
    keys={(BASE,0)}
    for fn in (lambda x:x[2],lambda x:x[3],lambda x:-x[4],lambda x:x[5],lambda x:x[6]):
        keys.update((x[0],x[1]) for x in sorted(scores,key=fn,reverse=True)[:12])
    pdev=[]
    for j,(cfg,f) in enumerate(sorted(keys)):
        m=portfolio(dev,cfg,f);pdev.append((cfg,f,m));progress('Utveckling: portfölj',j+1,len(keys))
    valid=[x for x in pdev if x[2]['n']>=30 and x[2]['net']>0 and x[2]['losses']>0]
    finalists=[(BASE,0,'RGG High 1.0')]
    objectives=[('Högsta netto',lambda x:x[2]['net']),('Högst träff',lambda x:x[2]['winrate']),
        ('Minsta snittförlust',lambda x:-x[2]['avgloss']),('Bäst netto/drawdown',lambda x:x[2]['net']/max(1,x[2]['dd'])),('Flest vinnare',lambda x:x[2]['wins'])]
    for label,fn in objectives:
        if valid:
            cfg,f,_=max(valid,key=fn);finalists.append((cfg,f,label))
    combined={}
    for cfg,f,label in finalists:combined.setdefault((cfg,f),[]).append(label)
    results=[]
    for (cfg,f),labels in combined.items():
        record={'name':' / '.join(labels),'config':cfg,'filter':FILTERS[f][0]}
        for p,rs in groups.items():
            record[p]=portfolio(rs,cfg,f,details=True)
            record[p+'_stress']=portfolio(rs,cfg,f,slip=SLIP+.003)
            # Exact same fee function for the baseline, hence exactly the same net.
            record[p+'_old_cost_net']=record[p]['net']
        results.append(record)
    return dict(results=results,variants=len(cfgs)*len(FILTERS),configs=len(cfgs),shortlist=len(keys),signals={p:len(rs) for p,rs in groups.items()},periods=PERIODS,fee=RATE,slippage=SLIP,capital=CAPITAL,position=POSITION,slots=SLOTS,validation='Retrospektiv historik före tidigare femårsperiod; ingen ny framåtriktad validering.')

def install(app,universe,history):
    root=Path(os.environ.get('RGG_HIGH2_STATE','/tmp/klar-rgg-high2'));root.mkdir(parents=True,exist_ok=True)
    file=root/'state.json'; lock=threading.RLock(); thread=None
    try:job=json.loads(file.read_text())
    except (OSError,ValueError):job=dict(status='idle',phase='Klar att starta',done=[],total=0,usable=0,errors=[],signals=0)
    if job['status']=='idle':
        try:
            snapshot=json.loads(Path(__file__).with_name('klar-rgg-high2-snapshot.json').read_text());cov=snapshot['coverage'];job.update(cov,status='complete',phase='Sparad sammanfattning',result=snapshot['result'],signals=sum(snapshot['result']['signals'].values()),snapshot=True)
        except (OSError,ValueError,KeyError):pass
    if job['status']=='running':job['status']='paused'
    def save():
        tmp=root/'state.tmp';tmp.write_text(json.dumps(job,ensure_ascii=False,allow_nan=False));tmp.replace(file)
    def progress(phase,done,total):
        with lock:job.update(phase=phase,stage_done=done,stage_total=total)
    def worker():
        try:
            if not job.get('items'):
                items,note=universe('SE');items=[x for x in items if x.get('exchange') in ('OMXSTO','FIRST_NORTH')]
                if not items:raise ValueError('Ingen verifierad svensk lista')
                with lock:job.update(items=items,total=len(items),note=note);save()
            def fetch(item):
                # The existing loader caches every long history; bypass its LRU for this bulk job.
                raw_loader=getattr(history.__globals__.get('_history_cached'),'__wrapped__',None)
                bars=raw_loader(item['symbol'],'SE','10y',None) if raw_loader else history(item,'SE','10y')
                return list(partition(bars,item['symbol'],item['exchange'])),len(bars)>=226
            todo=[x for x in job['items'] if x['symbol'] not in set(job['done'])]
            with lock:job.update(phase='Hämtar tio års data',stage_total=0)
            for i in range(0,len(todo),6):
                with lock:
                    if job['status']!='running':return
                with ThreadPoolExecutor(max_workers=6) as pool:
                    futures={pool.submit(fetch,x):x for x in todo[i:i+6]}
                    for f in as_completed(futures):
                        symbol=futures[f]['symbol']
                        with lock:
                            try:
                                rows,usable=f.result();(root/(symbol+'.json')).write_text(json.dumps(rows,allow_nan=False));job['signals']+=len(rows);job['usable']+=int(usable)
                                if not usable:job['errors'].append(symbol+': kort historik')
                            except Exception as e:job['errors'].append(symbol+': '+str(e)[:160])
                            job['done'].append(symbol);save()
            with lock:
                if job['status']!='running':return
                job['phase']='Beräknar kombinationer';save()
            rows=[]
            for symbol in job['done']:
                path=root/(symbol+'.json')
                if path.exists():rows.extend(json.loads(path.read_text()))
            result=research(rows,progress)
            with lock:job.update(status='complete',phase='Klart',result=result);save()
        except Exception as e:
            with lock:job.update(status='error',phase='Fel',error=str(e)[:400]);save()
    @app.get('/klar-rgg-high2',response_class=HTMLResponse)
    def high2_page():return Path(__file__).with_name('klar-rgg-high2.html').read_text(encoding='utf-8')
    @app.post('/api/klar-rgg-high2/start')
    def high2_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive():return {'status':job['status']}
            if job['status']=='complete':return {'status':'complete'}
            job.update(status='running',phase='Startar',error=None);save()
            thread=threading.Thread(target=worker,daemon=True);thread.start()
            return {'status':'running'}
    @app.post('/api/klar-rgg-high2/pause')
    def high2_pause():
        with lock:
            if job['phase']=='Hämtar tio års data':job['status']='paused';save()
            return {'status':job['status']}
    @app.get('/api/klar-rgg-high2')
    def high2_status():
        with lock:
            info={k:v for k,v in job.items() if k not in ('items','done','errors','result')};info.update(done=len(job['done']),errors=len(job['errors']),error_examples=job['errors'][:20])
            if job.get('result'):
                r=job['result'];info['result']={**r,'results':[{k:({a:b for a,b in v.items() if a not in ('trades','equity')} if isinstance(v,dict) else v) for k,v in x.items()} for x in r['results']]}
            return info
    @app.get('/api/klar-rgg-high2/export')
    def high2_export():
        with lock:return JSONResponse({'result':job.get('result'),'coverage':{k:job.get(k) for k in ('done','total','usable','errors','note')}},headers={'Content-Disposition':'attachment; filename=klar-rgg-high2.json'})
