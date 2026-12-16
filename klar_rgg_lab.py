"""RGG research, independent of production scanner. All orders are simulated."""
import itertools, json, math, os, threading, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean, pstdev
from fastapi.responses import HTMLResponse, JSONResponse

HOLDOUT = '2025-01-01'
WARMUP = 200
MAX_WAIT = 5
MAX_HOLD = 20
# Generic research assumptions, not brokerage instructions.
CAPITAL, POSITION, RISK, SLOTS = 22000, 3000, 150, 6
ENTRIES = ('L1 Open','L1 mitt','L2 Close','L3 Open','L3 Low','L3 Close','L3 Close - 0,5 ATR','L3 Close - 1 ATR','Lägsta L1–L3')
STOPS = ('L1 Close','L2 Low','Lägsta L1–L3','2 %','3 %','5 %','1,5 ATR')
TARGETS = ('1R','1,5R','2R','3R','4 %','6 %')
MODES = ('Stängning → nästa öppning','TP-limit + stängnings-SL','Vilande TP/SL nästa dag')
BASE = ('L1 Open',1,'L1 Close','2R',MODES[1],20)
DIP = ('L3 Low',5,'3 %','6 %',MODES[0],20)
FILTER_NAMES = ('Alla','L2 över mitt','L2 under/vid mitt','L3 över L1 High','L3 öppnar under L1 Open','L3 stark kropp','L3 stänger nära High','L3 nedre veke','L3 över SMA20','L3 under SMA20','L3 över SMA50','L3 över SMA200','SMA20 över SMA50','SMA20 uppåt','SMA50 uppåt','Pris under SMA20 över SMA50','RSI 14 under 50','RSI 14 45–65','RSI 14 stiger','MACD histogram positivt','MACD histogram stiger','ATR 14 1–3 %','ATR 14 3–6 %','Bollinger under mitt','Bollinger återtag','ADX över 25','DI+ över DI-','Stochastic kors upp','Volym ≥ 1,5x','Volym ≥ snitt','OBV uppåt','Låg 20-dagarsmomentum','Positiv 20-dagarsmomentum','Nästan 20-dagarsbotten','Över 20-dagars högsta före signal','Inside/rekyltrend','Likviditet ≥ 2 Mkr','Trend + volym','Rekyl + RSI','Stark L3 + trend')

def ema(values,n):
    out=[]; k=2/(n+1)
    for x in values: out.append(x if not out else out[-1]+k*(x-out[-1]))
    return out

def smooth(values,n=14):
    out=[]
    for x in values: out.append(x if not out else out[-1]+(x-out[-1])/n)
    return out

def features(bars):
    c=[b['close'] for b in bars]; h=[b['high'] for b in bars]; l=[b['low'] for b in bars]
    v=[b.get('volume') for b in bars]; tr=[]; up=[]; dn=[]; plus=[]; minus=[]; obv=[0]
    for i,x in enumerate(c):
        p=c[i-1] if i else x; u=h[i]-h[i-1] if i else 0; d=l[i-1]-l[i] if i else 0
        tr.append(max(h[i]-l[i],abs(h[i]-p),abs(l[i]-p))); up.append(max(0,x-p)); dn.append(max(0,p-x)); plus.append(u if u>max(0,d) else 0); minus.append(d if d>max(0,u) else 0)
        if i: obv.append(obv[-1]+((v[i] or 0) if x>p else -(v[i] or 0) if x<p else 0))
    atr=smooth(tr); gu=smooth(up); gd=smooth(dn); rsi=[100*a/(a+b) if a+b else 50 for a,b in zip(gu,gd)]
    pd=smooth(plus); md=smooth(minus); adx=smooth([100*abs(a-b)/(a+b) if a+b else 0 for a,b in zip(pd,md)])
    macd=[a-b for a,b in zip(ema(c,12),ema(c,26))]; hist=[a-b for a,b in zip(macd,ema(macd,9))]
    k=[]
    for i,x in enumerate(c):
        m=min(l[max(0,i-13):i+1]); M=max(h[max(0,i-13):i+1]); k.append(100*(x-m)/(M-m) if M>m else 50)
    return c,h,l,v,atr,rsi,pd,md,adx,hist,k,obv

def signals(bars,symbol,exchange):
    if len(bars)<WARMUP+MAX_WAIT+MAX_HOLD+1: return []
    if any(a['date']>=b['date'] for a,b in zip(bars,bars[1:])): raise ValueError('Datum ej strikt stigande')
    c,h,l,v,atr,rsi,pd,md,adx,hist,k,obv=features(bars); rows=[]
    for i in range(WARMUP-1,len(bars)-MAX_WAIT-MAX_HOLD-1):
        a,b,d=bars[i-2:i+1]; o1,c1=a['open'],a['close']; o2,c2=b['open'],b['close']; o3,c3=d['open'],d['close']
        if not (10<=c3<=250 and c1<o1 and o2<c1<c2<=o1 and o3<c3 and c3>o1): continue
        future=bars[i+1:i+MAX_WAIT+MAX_HOLD+2]
        if d['date']<HOLDOUT and future[-1]['date']>=HOLDOUT: continue
        s20=mean(c[i-19:i+1]); s50=mean(c[i-49:i+1]); s200=mean(c[i-199:i+1]); p20=mean(c[i-24:i-4]); p50=mean(c[i-54:i-4]); prev20=mean(c[i-20:i]); sd=pstdev(c[i-20:i]); vol=v[i-20:i]; vok=v[i] is not None and all(x is not None for x in vol) and mean(vol)>0
        rv=v[i]/mean(vol) if vok else None; liquid=vok and mean(c[j]*v[j] for j in range(i-19,i+1) if v[j] is not None)>=2_000_000
        rng=max(d['high']-d['low'],1e-12); strong=(c3-o3)/rng>=.6; trend=c3>s50 and s20>s50; above=c3>s20; below=c3<s20
        fl=[True,c2>(o1+c1)/2,c2<=(o1+c1)/2,c3>a['high'],o3<o1,strong,(d['high']-c3)/rng<=.2,(min(o3,c3)-d['low'])/rng>=.4,above,below,c3>s50,c3>s200,s20>s50,s20>p20,s50>p50,below and c3>s50,rsi[i]<50,45<=rsi[i]<=65,rsi[i]>rsi[i-1],hist[i]>0,hist[i]>hist[i-1],.01<=atr[i]/c3<.03,.03<=atr[i]/c3<=.06,below,c[i-1]<prev20-2*sd and c3>prev20-2*sd,adx[i]>25,pd[i]>md[i],k[i]>mean(k[i-2:i+1]) and k[i-1]<=mean(k[i-3:i]),rv is not None and rv>=1.5,rv is not None and rv>=1,vok and all(x is not None for x in v[i-5:i+1]) and obv[i]>obv[i-5],c3<c[i-20],c3>c[i-20],min(l[i-2:i+1])<=min(l[i-19:i+1])*1.02,c3>max(h[i-22:i-2]),below and s20<s50,bool(liquid),trend and rv is not None and rv>=1,below and rsi[i]>rsi[i-1],strong and trend]
        rows.append(dict(symbol=symbol,exchange=exchange,date=d['date'],period='dev' if d['date']<HOLDOUT else 'test',a=[a[x] for x in ('open','high','low','close')],b=[b[x] for x in ('open','high','low','close')],c=[d[x] for x in ('open','high','low','close')],atr=atr[i],filters=[j for j,x in enumerate(fl) if x],future=[[x['date'],x['open'],x['high'],x['low'],x['close']] for x in future]))
    return rows

def commission(value,fee): return max(1,value*fee)

def simulate(row,cfg,fee=.0025,slip=.0015):
    entry,wait,stop,tp,mode,hold=cfg; a,b,c=row['a'],row['b'],row['c']; atr=row['atr']; fs=row['future'];
    lm=dict(zip(ENTRIES,(a[0],(a[0]+a[3])/2,b[3],c[0],c[2],c[3],c[3]-.5*atr,c[3]-atr,min(a[2],b[2],c[2]))))[entry]
    if not 10<=lm<=250: return None
    sl=dict(zip(STOPS,(a[3],b[2],min(a[2],b[2],c[2]),lm*.98,lm*.97,lm*.95,lm-1.5*atr)))[stop]
    risk=lm-sl
    if not 0<risk<lm: return None
    qty=int(min(POSITION/lm,RISK/risk));
    if qty<=0: return None
    reserved=qty*lm+commission(qty*lm,fee)
    # Strictly traded through the limit unless the opening price is at/below it.
    j=next((k for k,x in enumerate(fs[:wait]) if x[1]<=lm or x[3]<lm),None)
    if j is None: return dict(date=row['date'],end=fs[wait-1][0],symbol=row['symbol'],filled=False,reserved=reserved)
    fill=min(lm,fs[j][1]); gap=fill<=sl
    # Fixed-percentage stops are measured from the actual entry, while structural stops stay fixed.
    if stop in ('2 %','3 %','5 %'): sl=fill*(1-float(stop.split()[0])/100);gap=False
    elif stop=='1,5 ATR': sl=fill-1.5*atr;gap=fill<=sl
    if tp.endswith('R'): target=fill+float(tp[:-1].replace(',','.'))*risk
    else: target=fill*(1+float(tp.split()[0])/100)
    if sl<fill and tp.endswith('R'): target=fill+float(tp[:-1].replace(',','.'))*(fill-sl)
    end=j; reason='Tid'; price=None; limit_mode=mode!=MODES[0]; hard=mode==MODES[2]
    # All buys placed after L3. No intraday TP/SL before evening of fill day.
    for k in range(j,j+hold):
        date,op,hi,lo,cl=fs[k]; end=k
        if k>j and hard:
            if op<=sl: price=op*(1-slip);reason='Gap SL';break
            if op>=target: price=op;reason='TP';break
            if lo<=sl: price=sl*(1-slip);reason='SL (först vid dubbelträff)';break
            if hi>target: price=target;reason='TP';break
        elif k>j and limit_mode:
            if op>=target: price=op;reason='TP';break
            if hi>target: price=target;reason='TP';break
        if cl<=sl:
            end=k+1;price=fs[end][1]*(1-slip);reason='SL stängning';break
        if not limit_mode and cl>=target:
            end=k+1;price=fs[end][1]*(1-slip);reason='TP stängning';break
        if k==j+hold-1:
            end=k+1;price=fs[end][1]*(1-slip)
    cost=qty*fill; proceeds=qty*price; pnl=proceeds-cost-commission(cost,fee)-commission(proceeds,fee)
    return dict(date=row['date'],end=fs[end][0],symbol=row['symbol'],filled=True,reserved=reserved,pnl=pnl,reason=reason,days=end-j+1,fill=fill,limit=lm,stop=sl,target=target,qty=qty,gap=gap,entry_date=fs[j][0],exit=price)

def metrics(trades,orders=None,dd=None):
    p=[t['pnl'] for t in trades]; w=[x for x in p if x>0]; l=[x for x in p if x<0]; gp=sum(w); gl=-sum(l)
    return dict(n=len(p),wins=len(w),losses=len(l),flat=len(p)-len(w)-len(l),winrate=round(100*len(w)/len(p),2) if p else 0,net=round(sum(p),2),avg=round(mean(p),2) if p else 0,avgwin=round(mean(w),2) if w else 0,avgloss=round(-mean(l),2) if l else 0,pf=round(gp/gl,3) if gl else None,worst=round(min(p),2) if p else 0,days=round(mean(t['days'] for t in trades),1) if p else 0,gaps=sum(t['gap'] for t in trades),orders=orders,dd=round(dd,2) if dd is not None else None)

def independent(rows,cfg,filter_id,fee,slip):
    orders=[t for r in rows if filter_id in r['filters'] and (t:=simulate(r,cfg,fee,slip)) is not None]
    return metrics([t for t in orders if t['filled']],len(orders))

def portfolio(rows,cfg,filter_id,fee,slip,details=False):
    pending=[]; cash=CAPITAL; realized=CAPITAL; peak=CAPITAL; dd=0; closed=[]; placed=0; skipped=0
    def settle(through):
        nonlocal pending,cash,realized,peak,dd
        due=sorted([t for t in pending if t['end']<=through],key=lambda t:(t['end'],t['symbol']))
        pending=[t for t in pending if t['end']>through]
        for t in due:
            pnl=t.get('pnl',0);cash+=t['reserved']+pnl;realized+=pnl;peak=max(peak,realized);dd=max(dd,peak-realized)
            if t['filled']:closed.append(t)
    # Alphabetic tie-break is fixed before any future price is read. Reserve slots and cash at evening placement.
    for r in sorted(rows,key=lambda x:(x['date'],x['symbol'])):
        if filter_id not in r['filters']:continue
        settle(r['date'])
        t=simulate(r,cfg,fee,slip)
        if not t:continue
        if len(pending)>=SLOTS or cash<t['reserved'] or any(p['symbol']==r['symbol'] for p in pending):skipped+=1;continue
        pending.append(t);cash-=t['reserved'];placed+=1
    settle('9999-12-31');stat=metrics(closed,placed,dd);stat['skipped']=skipped
    if details:stat['trades']=closed
    return stat

def rank_score(m):
    return m['avg']*math.sqrt(m['n']) if m['n']>=30 else -1e20

def research(rows,fee,slip,progress=lambda *a:None):
    dev=[r for r in rows if r['period']=='dev']; test=[r for r in rows if r['period']=='test'];
    if not dev or not test:raise ValueError('Både utvecklingsperiod och senare testperiod måste ha signaler.')
    grid=list(itertools.product(ENTRIES,(1,5),STOPS,TARGETS,MODES,(20,)))
    scores=[]
    for i,cfg in enumerate(grid):
        m=independent(dev,cfg,0,fee,slip);scores.append((cfg,0,m))
        if i%50==0:progress('Entry/exit',i,len(grid))
    def top(items,n):
        valid=[x for x in items if x[2]['n']>=30]
        if not valid:return []
        out=[]
        for key in (lambda x:rank_score(x[2]),lambda x:x[2]['net'],lambda x:x[2]['winrate'],lambda x:x[2]['wins'],lambda x:-x[2]['avgloss'] if x[2]['net']>0 and x[2]['losses'] else -1e20):
            out.extend(sorted(valid,key=key,reverse=True)[:n])
        return list({(x[0],x[1]):x for x in out}.values())
    stage1=top(scores,3); configs=list(dict.fromkeys([BASE,DIP]+[x[0] for x in stage1])); filtered=[]
    combos=[(cfg[:-1]+(hold,),f) for cfg in configs for hold in (10,20) for f in range(len(FILTER_NAMES))]
    for i,(cfg,f) in enumerate(combos):
        filtered.append((cfg,f,independent(dev,cfg,f,fee,slip)))
        if i%25==0:progress('Indikatorfilter',i,len(combos))
    # Portfolio candidates and the fixed benchmarks. Holdout is not consulted during selection.
    candidates=list({(cfg,f) for cfg,f,_ in top(filtered+scores,5)}|{(BASE,0),(DIP,0)})
    candidates.sort(); pdev=[]
    for i,(cfg,f) in enumerate(candidates):
        pdev.append((cfg,f,portfolio(dev,cfg,f,fee,slip)))
        progress('Portföljval',i+1,len(candidates))
    chosen=top(pdev,2); keys=list(dict.fromkeys([(BASE,0),(DIP,0)]+[(x[0],x[1]) for x in chosen]))
    results=[]
    for cfg,f in keys:
        # Do not rerank using this later period. Stress test the exact selected rule.
        tr=portfolio(test,cfg,f,fee,slip,True); trades=tr.pop('trades'); result=dict(config=list(cfg),filter=FILTER_NAMES[f],dev=portfolio(dev,cfg,f,fee,slip),test=tr,stress=portfolio(test,cfg,f,fee,slip+.003),trades=trades)
        if (cfg,f)==(BASE,0):result['name']='Original KLAR KLICK'
        elif (cfg,f)==(DIP,0):result['name']='DIPP & FLIPP'
        else:result['name']='Kandidat vald på tidig period'
        results.append(result)
    progress('Klart',1,1)
    return dict(results=results,variants=len(grid)+len(combos),dev_signals=len(dev),test_signals=len(test),first=min(r['date'] for r in rows),last=max(r['date'] for r in rows),holdout=HOLDOUT,fee=fee,slippage=slip,capital=CAPITAL,position=POSITION,risk=RISK,slots=SLOTS)

def install(app,universe,history):
    base=Path(os.environ.get('RGG_LAB_STATE','/tmp/klar-rgg-lab-v1'));base.mkdir(parents=True,exist_ok=True)
    statefile=base/'state.json'; lock=threading.RLock(); thread=None
    def read():
        try:return json.loads(statefile.read_text())
        except (OSError,ValueError):return dict(status='idle',phase='Klar att starta',done=[],total=0,errors=[],usable=0,signals=0,result=None,note='')
    job=read()
    if job['status']=='running':job['status']='paused'
    def save():
        p=base/'state.tmp';p.write_text(json.dumps(job,ensure_ascii=False,allow_nan=False));p.replace(statefile)
    def progress(phase,done,total):
        with lock:job.update(phase=phase,stage_done=done,stage_total=total)
    def worker():
        try:
            if not job.get('items'):
                items,note=universe('SE'); items=[x for x in items if x.get('exchange') in ('OMXSTO','FIRST_NORTH')]
                if not items:raise ValueError('Inga verifierade OMX Stockholm/First North-symboler')
                with lock:job.update(items=items,total=len(items),note=note,phase='Hämtar fem års dagskurser');save()
            todo=[x for x in job['items'] if x['symbol'] not in set(job['done'])]
            def fetch(item):
                bars=history(item,'SE','5y');return signals(bars,item['symbol'],item['exchange']),len(bars)>=WARMUP+MAX_WAIT+MAX_HOLD+1
            # Small batches keep concurrency modest and progress resumable within the server filesystem.
            for i in range(0,len(todo),4):
                with lock:
                    if job['status']!='running':return
                with ThreadPoolExecutor(max_workers=4) as ex:
                    futures={ex.submit(fetch,x):x for x in todo[i:i+4]}
                    for f in as_completed(futures):
                        item=futures[f];symbol=item['symbol']
                        with lock:
                            try:
                                rows,usable=f.result(); p=base/(symbol.replace('/','_')+'.json');p.write_text(json.dumps(rows,allow_nan=False));job['signals']+=len(rows);job['usable']+=int(usable)
                                if not usable:job['errors'].append(symbol+': kort historik')
                            except Exception as e:job['errors'].append(symbol+': '+str(e)[:140])
                            job['done'].append(symbol);save()
            with lock:
                if job['status']!='running':return
                job['phase']='Beräknar varianter';save()
            rows=[]
            for symbol in job['done']:
                p=base/(symbol.replace('/','_')+'.json')
                if p.exists():rows.extend(json.loads(p.read_text()))
            result=research(rows,job['fee'],job['slip'],progress)
            with lock:job.update(status='complete',phase='Klart',result=result);save()
        except Exception as e:
            with lock:job.update(status='error',phase='Fel',error=str(e)[:400]);save()
    @app.get('/klar-rgg-lab',response_class=HTMLResponse)
    def page():return Path(__file__).with_name('klar-rgg-lab.html').read_text(encoding='utf-8')
    @app.post('/api/klar-rgg-lab/start')
    def start(fee_pct:float=.25,slip_pct:float=.15):
        nonlocal thread
        if not math.isfinite(fee_pct) or not math.isfinite(slip_pct) or not 0<=fee_pct<=2 or not 0<=slip_pct<=2:return JSONResponse({'error':'Ogiltiga kostnader'},status_code=422)
        with lock:
            if thread and thread.is_alive():return {'status':job['status']}
            if job['status']=='complete':return {'status':'complete'}
            job.update(status='running',phase='Startar',fee=fee_pct/100,slip=slip_pct/100,error=None);save();thread=threading.Thread(target=worker,daemon=True);thread.start();return {'status':'running'}
    @app.post('/api/klar-rgg-lab/pause')
    def pause():
        with lock:
            if job['phase']=='Hämtar fem års dagskurser':job['status']='paused';save()
            return {'status':job['status']}
    @app.get('/api/klar-rgg-lab')
    def status():
        with lock:
            info={k:v for k,v in job.items() if k not in ('items','done','errors','result')};info.update(done=len(job['done']),errors=len(job['errors']),error_examples=job['errors'][:20]);result=job.get('result')
            if result:info['result']={**result,'results':[{k:v for k,v in r.items() if k!='trades'} for r in result['results']]}
            return info
    @app.get('/api/klar-rgg-lab/export')
    def export():
        with lock:return JSONResponse({'result':job.get('result'),'coverage':{k:job[k] for k in ('done','total','usable','errors','note')}},headers={'Content-Disposition':'attachment; filename=klar-rgg-lab.json'})
