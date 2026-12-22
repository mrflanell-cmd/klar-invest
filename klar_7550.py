"""Forward paper test of exploratory KLAR KLICK 75/50; no brokerage actions."""
import json, threading, math
from datetime import datetime, date, time, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

ROOT=Path(__file__).parent
CAPITAL=22000
POSITION=3000
SLOTS=6
def fee(value): return max(1,value*.0025)

def signal(symbol,bars):
    if len(bars)<3:return None
    a,b,c=bars[-3:]
    if not (10<=c['close']<=250 and a['close']<a['open'] and b['open']<a['close']<b['close']<=a['open'] and c['open']<c['close'] and c['close']>a['open']):return None
    entry=a['open']+.75*(a['close']-a['open'])
    stop=b['low']; tp=entry+.5*(c['high']-c['low'])
    if not (10<=entry<=250 and 0<stop<entry<tp):return None
    qty=int(POSITION/entry)
    return dict(symbol=symbol,date=c['date'],entry=entry,stop=stop,tp=tp,qty=qty,
                reserve=qty*entry+fee(qty*entry),risk=qty*(entry-stop),ratio=(c['close']-c['open'])/(a['open']-a['close']),bars=[a,b,c])

def replay(s,bars):
    # Orders begin only following the closing signal; daily OHLC conservative fill assumption.
    seq=[b for b in bars if b['date']>s['date']]
    lm,sl,tp,qty=(s[k] for k in ('entry','stop','tp','qty'))
    out=dict(status='pending',asof=bars[-1]['date'],days=len(seq))
    j=next((i for i,b in enumerate(seq[:5]) if b['open']<=lm or b['low']<lm),None)
    if j is None:
        if len(seq)>=5:out.update(status='missed',exit_date=seq[4]['date'])
        return out
    fill=min(lm,seq[j]['open']);paid=qty*fill
    out.update(status='open',fill=fill,fill_date=seq[j]['date'],entry_gap=fill<=sl)
    def close(k,px,reason):
        got=qty*px
        return dict(out,status='closed',exit_date=seq[k]['date'],exit=px,reason=reason,pnl=round(got-paid-fee(paid)-fee(got),2),gap=reason=='SL' and seq[k]['open']<sl)
    for k in range(j,min(j+20,len(seq))):
        b=seq[k]
        if k>j and (b['open']>=tp or b['high']>tp):return close(k,max(tp,b['open']),'TP')
        reason='SL' if b['close']<=sl else 'Tid' if k==j+19 else None
        if reason:
            if k+1<len(seq):return close(k+1,seq[k+1]['open']*.9985,reason)
            return dict(out,status='exit_pending',reason=reason)
    return out

def eligible(day):
    if not day:return False
    now=datetime.now(ZoneInfo("Europe/Stockholm"))
    next_day=date.fromisoformat(day)+timedelta(days=1)
    while next_day.weekday()>=5:next_day+=timedelta(days=1)
    return now.date()<next_day or (now.date()==next_day and now.time()<time(9))

def install(app,history):
    symbols=sorted(set(json.loads((ROOT/'klar-color-universe.json').read_text())))
    lock=threading.Lock(); job=dict(status='idle',done=0,total=len(symbols),signals=[])
    def worker():
        rows=[]; errors=[]; dates=[]
        try:
            def fetch(sym):
                bars=history({'symbol':sym},'SE','3mo')
                return bars[-1]['date'],signal(sym,bars)
            with ThreadPoolExecutor(max_workers=6) as pool:
                tasks={pool.submit(fetch,s):s for s in symbols}
                for f in as_completed(tasks):
                    try:
                        date,row=f.result(); dates.append(date)
                        if row:rows.append(row)
                    except Exception as e:errors.append(tasks[f]+': '+str(e)[:120])
                    with lock:job.update(done=len(dates)+len(errors),errors_count=len(errors))
            if not dates:raise ValueError('Ingen OHLC kunde hämtas')
            latest=max(dates)
            with lock:job.update(status='complete',date=latest,signals=sorted([r for r in rows if r['date']==latest],key=lambda r:r['symbol']),stale=sum(d<latest for d in dates),errors_count=len(errors),usable=len(dates))
        except Exception as e:
            with lock:job.update(status='error',error=str(e))
    @app.get('/klar-7550',response_class=HTMLResponse)
    def page():return (ROOT/'klar-7550.html').read_text()
    @app.get('/api/klar-7550')
    def status():
        with lock:return JSONResponse(dict(job,eligible=eligible(job.get("date"))))
    @app.post('/api/klar-7550')
    def start():
        with lock:
            if job['status']=='running':return {'status':'running'}
            job.clear();job.update(status='running',done=0,total=len(symbols),signals=[])
            threading.Thread(target=worker,daemon=True).start()
        return {'status':'running'}
    @app.post('/api/klar-7550/replay')
    def update(payload:dict):
        sym=payload.get('symbol');date=payload.get('date')
        if sym not in symbols or not isinstance(date,str):raise HTTPException(400,'Ogiltig signal')
        try:bars=history({'symbol':sym},'SE','1y')
        except Exception as e:raise HTTPException(503,'Kursdata saknas')
        at=next((i for i,b in enumerate(bars) if b['date']==date),-1)
        if at<2:raise HTTPException(422,'Signalens historik saknas')
        s=signal(sym,bars[:at+1])
        if s is None:raise HTTPException(422,'Signalen kan inte längre verifieras')
        # Check saved signal prices against current vendor history, e.g. corporate actions.
        for key in ('entry','stop','tp'):
            try:valid=math.isclose(float(payload[key]),s[key],rel_tol=1e-7,abs_tol=1e-7)
            except (KeyError,ValueError,TypeError):valid=False
            if not valid:raise HTTPException(422,'Historisk kurs har ändrats; granska manuellt')
        return replay(s,bars)
