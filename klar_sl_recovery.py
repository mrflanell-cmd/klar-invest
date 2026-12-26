"""Independent paired stop research, bounded memory and explicit start."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock, Thread
import json
from fastapi.responses import HTMLResponse
from klar_golden_formula import signals, ROOT

HORIZONS = (5, 10, 20, 60)
MODELS = [(common, name) for common in (False, True) for name in ('L1 Close', 'L2 Low')]
RESULT = Path('/tmp/klar-sl-recovery-result-v2.json')

def accumulator():
    return dict(trades=0, stops=0, wins=0, losses=0, net=0., loss_total=0., recovery={h: [0,0,0] for h in HORIZONS})

def accumulate(r, common, name, a):
    # The simulation is unchanged; retain counters, not every candle/feature row.
    lm=r['levels']['L1 Open']; sl=r['levels'][name]; fs=r['fs']
    if not 10<=lm<=250 or not 0<sl<lm or not (fs[0,0]<=lm or fs[0,2]<lm): return
    fill=min(lm,fs[0,0]); qty=int(3100/lm); tp=lm+2*(lm-(r['stop'] if common else sl))
    for k in range(60):
        op,hi,lo,cl=fs[k]
        if k>0 and (op>=tp or hi>tp): px=max(op,tp); break
        if cl<sl:
            px=fs[k+1,0]*.9985; a['stops']+=1
            for h,v in a['recovery'].items():
                if k+1+h<=len(fs):
                    v[0]+=1; peak=max(fs[k+1:k+1+h,1]); v[1]+=int(peak>=fill); v[2]+=int(peak>=tp)
            break
    else: px=fs[60,0]*.9985
    buy=qty*fill; sell=qty*px
    pnl=float(sell-buy-max(1,buy*.0025)-max(1,sell*.0025))
    a['trades']+=1; a['net']+=pnl; a['wins']+=int(pnl>0); a['losses']+=int(pnl<0)
    if pnl<0: a['loss_total']+=pnl

def summarize(common, name, a):
    return dict(stop=name, common_tp=common, trades=a['trades'], stops=a['stops'], wins=a['wins'], losses=a['losses'], net=round(a['net'],2), loss_total=round(a['loss_total'],2), avg_loss=round(a['loss_total']/a['losses'],2) if a['losses'] else None, winrate=round(100*a['wins']/a['trades'],2) if a['trades'] else None, recovery={h:dict(n=v[0],entry_n=v[1],tp_n=v[2],entry_pct=round(100*v[1]/v[0],2) if v[0] else None,tp_pct=round(100*v[2]/v[0],2) if v[0] else None) for h,v in a['recovery'].items()})

def install_recovery(app,history):
    lock=Lock(); state={'status':'idle'}
    # Preserve the last verified public result across free-instance redeploys.
    for result_file in (RESULT, ROOT/'klar-sl-recovery-results.json'):
        try:
            cached=json.loads(result_file.read_text())
            if cached.get('status')=='complete':
                state.update(cached)
                break
        except (OSError,ValueError): pass
    def run():
        try:
            syms=sorted(set(json.loads((ROOT/'klar-color-universe.json').read_text())))
            with lock: state.update(total=len(syms),done=0,usable=0,signals=0,censored=0)
            acc={m:accumulator() for m in MODELS}; errors=[]; total_signals=usable=censored=0
            def load(s):
                p=Path('/tmp/klar-golden-formula-v1')/(s+'.json')
                bars=json.loads(p.read_text()) if p.exists() else history({'symbol':s},'SE','5y',use_cache=False)
                rr,cc=signals(bars,s)
                return rr,cc,len(bars)
            # Maintain at most four pending data loads, release each completed ticker immediately.
            with ThreadPoolExecutor(max_workers=4) as pool:
                it=iter(syms); pending=deque()
                for _ in range(min(4,len(syms))):
                    s=next(it); pending.append((s,pool.submit(load,s)))
                while pending:
                    s,f=pending.popleft()
                    try:
                        rr,cc,n=f.result(); usable+=int(n>=20); censored+=cc; total_signals+=len(rr)
                        for r in rr:
                            for m,a in acc.items(): accumulate(r,*m,a)
                        del rr
                        if 'r' in locals(): del r
                    except Exception as e: errors.append(s+': '+str(e))
                    del f
                    with lock:
                        state.update(done=state['done']+1,usable=usable,signals=total_signals,censored=censored)
                    nxt=next(it,None)
                    if nxt is not None: pending.append((nxt,pool.submit(load,nxt)))
            result=dict(status='complete',total=len(syms),done=len(syms),usable=usable,signals=total_signals,censored=censored,results=[summarize(*m,a) for m,a in acc.items()],errors=errors)
            try:
                tmp=RESULT.with_suffix('.tmp'); tmp.write_text(json.dumps(result)); tmp.replace(RESULT)
            except OSError: pass # ephemeral disk is best-effort; do not lose an otherwise complete result
            with lock: state.update(result)
        except Exception as e:
            with lock: state.update(status='error',error=str(e))
    @app.get('/api/klar-sl-recovery')
    def status():
        with lock: return dict(state)
    @app.post('/api/klar-sl-recovery')
    def start(force:bool=False):
        with lock:
            if state['status']=='running' or (state['status']=='complete' and not force): return dict(state)
            state.clear();state.update(status='running');Thread(target=run,daemon=True).start()
            return dict(state)
    @app.get('/klar-sl-recovery',response_class=HTMLResponse)
    def page():
        return """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><title>KLAR SL & Recovery Lab</title><style>body{background:#101820;color:#eee;font:16px system-ui;padding:20px}button{padding:12px}pre{white-space:pre-wrap}</style><h1>KLAR SL & Recovery Lab</h1><p>3100 kr, L1 Open, dagsstängning under SL, nästa öppning, 60 dagar, courtage 0,25%, slippage 0,15%. Oberoende affärer utan kapitalbegränsning. Återhämtning mäts efter SL, endast full uppföljning.</p><button id="start" onclick="fetch('/api/klar-sl-recovery',{method:'POST'}).then(refresh)">Starta backtest</button><button id="again" hidden onclick="if(confirm('Starta en ny körning?'))fetch('/api/klar-sl-recovery?force=true',{method:'POST'}).then(refresh)">Kör om</button><pre id="result"></pre><script>async function refresh(){let r=await fetch('/api/klar-sl-recovery');let j=await r.json();document.getElementById('result').textContent=JSON.stringify(j,null,2);document.getElementById('start').disabled=j.status==='running'||j.status==='complete';document.getElementById('again').hidden=j.status!=='complete'}refresh();setInterval(refresh,3000)</script>"""
    # No automatic research run on startup. A new run requires explicitly pressing Start.
