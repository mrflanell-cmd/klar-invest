
# Independent paired stop research
from klar_golden_formula import signals, ROOT
from concurrent.futures import ThreadPoolExecutor
import threading, json, math
from pathlib import Path
from fastapi.responses import HTMLResponse
def install_recovery(app,history):
    state={'status':'idle'}
    def run():
        try:
            syms=sorted(set(json.loads((ROOT/'klar-color-universe.json').read_text())))
            state.update(total=len(syms),done=0)
            rows=[]; errors=[]
            def load(s):
                p=Path('/tmp/klar-golden-formula-v1')/(s+'.json')
                bars=json.loads(p.read_text()) if p.exists() else history({'symbol':s},'SE','5y')
                return signals(bars,s)[0]
            with ThreadPoolExecutor(max_workers=4) as pool:
                for s,f in zip(syms,[pool.submit(load,s) for s in syms]):
                    try: rows.extend(f.result())
                    except Exception as e: errors.append(s+': '+str(e))
                    state['done']+=1
            out=[]
            for common in (False,True):
                for name in ('L1 Close','L2 Low'):
                    pnl=[]; stops=0; rec={h:[0,0,0] for h in (5,10,20,60)}
                    for r in rows:
                        lm=r['levels']['L1 Open']; sl=r['levels'][name]; fs=r['fs']
                        if not 10<=lm<=250 or not 0<sl<lm or not (fs[0,0]<=lm or fs[0,2]<lm):continue
                        fill=min(lm,fs[0,0]); qty=int(3100/lm); tp=lm+2*(lm-(r['stop'] if common else sl))
                        for k in range(60):
                            op,hi,lo,cl=fs[k]
                            if k>0 and (op>=tp or hi>tp):px=max(op,tp);break
                            if cl<sl:
                                px=fs[k+1,0]*.9985;stops+=1
                                for h,v in rec.items():
                                    if k+1+h<=len(fs):
                                        v[0]+=1
                                        peak=max(fs[k+1:k+1+h,1])
                                        v[1]+=int(peak>=fill)
                                        v[2]+=int(peak>=tp)
                                break
                        else:px=fs[60,0]*.9985
                        buy=qty*fill;sell=qty*px
                        pnl.append(float(sell-buy-max(1,buy*.0025)-max(1,sell*.0025)))
                    losses=[p for p in pnl if p<0]
                    out.append(dict(stop=name,common_tp=common,trades=len(pnl),stops=stops,net=round(sum(pnl),2),loss_total=round(sum(losses),2),avg_loss=round(sum(losses)/len(losses),2) if losses else None,winrate=round(100*sum(p>0 for p in pnl)/len(pnl),2) if pnl else None,recovery={h:dict(n=v[0],entry_pct=round(100*v[1]/v[0],2) if v[0] else None,tp_pct=round(100*v[2]/v[0],2) if v[0] else None) for h,v in rec.items()}))
            state.update(status='complete',signals=len(rows),results=out,errors=errors)
        except Exception as e:state.update(status='error',error=str(e))
    @app.get('/api/klar-sl-recovery')
    def status():return state
    @app.post('/api/klar-sl-recovery')
    def start():
        if state['status']!='running':
            state.clear();state.update(status='running');threading.Thread(target=run,daemon=True).start()
        return state
    @app.get('/klar-sl-recovery',response_class=HTMLResponse)
    def page():
        return """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width"><title>KLAR SL & Recovery Lab</title><style>body{background:#101820;color:#eee;font:16px system-ui;padding:20px}button{padding:12px}pre{white-space:pre-wrap}</style><h1>KLAR SL & Recovery Lab</h1><p>3100 kr, L1 Open, dagsstängning under SL, nästa öppning, 60 dagar, courtage 0,25%, slippage 0,15%. Oberoende affärer utan kapitalbegränsning. Återhämtning mäts efter SL, endast full uppföljning.</p><button onclick="fetch('/api/klar-sl-recovery',{method:'POST'}).then(refresh)">Starta backtest</button><pre id="result"></pre><script>async function refresh(){let r=await fetch('/api/klar-sl-recovery');document.getElementById('result').textContent=JSON.stringify(await r.json(),null,2)}refresh();setInterval(refresh,3000)</script>"""
    start()
