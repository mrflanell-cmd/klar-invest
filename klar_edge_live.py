from collections import defaultdict
from threading import Thread
from fastapi.responses import HTMLResponse
import itertools

def install(app, universe, history):
    job={"status":"idle"}
    def worker():
        try:
            items,note=universe("SE")
            items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
            job.update(total=len(items),note=note,done=0,errors=[],rows=[],colors={})
            stats=defaultdict(lambda:[0,0,0,0.,0.,0])
            colors=defaultdict(int)
            for item in items:
                try:
                    b=history(item,"SE","5y")
                    for i in range(2,len(b)-21):
                        a,z,c=b[i-2:i+1]; f=b[i+1]
                        if c["date"]<"2022-01-01":continue
                        color=lambda x:"G" if x["close"]>x["open"] else "R" if x["close"]<x["open"] else "D"
                        p="".join(map(color,(a,z,c)))
                        tags=[p]
                        if p=="RGG" and z["open"]<a["close"]<z["close"]<=a["open"]<c["close"]:tags.append("KLAR")
                        if p=="RRG" and a["close"]<z["open"]<a["open"] and z["close"]<a["close"]:
                            if c["close"]>(a["open"]+a["close"])/2:tags.append("RRG50")
                            if c["close"]>a["open"]:tags.append("RRG100")
                        for tag in tags:
                            split="validation" if c["date"]>="2025-01-01" else "discovery"
                            colors[(split,tag,color(f))]+=1
                            if tag not in ("KLAR","RRG50","RRG100"):continue
                            for k,x in enumerate((a,z,c),1):
                                for level in ("open","close","low","high","mid"):
                                    e=(x["open"]+x["close"])/2 if level=="mid" else x[level]
                                    for sk,s in enumerate((a["low"],z["low"],c["low"]),1):
                                        if s>=e:continue
                                        fill=next((t for t in range(i+1,i+6) if b[t]["low"]<=e),None)
                                        for rr in (.5,1,1.5,2,3,5):
                                            key=(split,tag,color(f),k,level,sk,rr)
                                            v=stats[key];v[0]+=1
                                            if fill is None:continue
                                            ep=min(e,b[fill]["open"])
                                            if ep<=s:continue
                                            v[1]+=1;tp=ep+rr*(ep-s);out=b[min(fill+19,len(b)-1)]["close"]
                                            for t in range(fill,min(fill+20,len(b))):
                                                q=b[t]
                                                if t>fill and q["open"]<=s:out=q["open"];break
                                                if q["low"]<=s:out=s;break
                                                if t>fill and q["high"]>=tp:out=max(tp,q["open"]);v[5]+=1;break
                                            net=1000*(out/ep-1)-2
                                            v[2]+=net>0;v[3]+=max(net,0);v[4]+=max(-net,0)
                except Exception as exc:job["errors"].append(item["symbol"]+": "+str(exc)[:150])
                job["done"]+=1
            job.update(status="complete",colors=[[*k,v] for k,v in colors.items()],rows=[[*k,*v,100*v[2]/v[1] if v[1] else None,v[3]-v[4]] for k,v in stats.items()])
        except Exception as exc:job.update(status="error",error=str(exc))
    @app.post("/api/klar-edge-lab/start")
    def start():
        if job["status"]!="running":
            job.clear();job["status"]="running";Thread(target=worker,daemon=True).start()
        return {"status":job["status"]}
    @app.get("/api/klar-edge-lab")
    def result():return job
    @app.get("/klar-edge-lab",response_class=HTMLResponse)
    def page():
        return """<meta charset=utf-8><title>KLAR EDGE LAB</title><style>body{background:#111;color:#eee;font:16px system-ui;padding:24px}button{padding:14px}pre{white-space:pre-wrap}</style><h1>KLAR EDGE LAB</h1><p>Alla priser, obegränsade affärer. Fas 1: färg, entry, SL, RR och L4. L4-grupper är retrospektiva, inte köpfilter.</p><button onclick="fetch('/api/klar-edge-lab/start',{method:'POST'}).then(refresh)">STARTA BACKTEST</button><pre id="out"></pre><script>async function refresh(){let r=await fetch('/api/klar-edge-lab');let j=await r.json();document.getElementById('out').textContent=JSON.stringify(j,null,2)}refresh();setInterval(refresh,5000)</script>"""

    install_l4(app, universe, history)

# Independent L4-only study. The existing EDGE LAB remains unchanged.
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock
from pathlib import Path
import json

L4_RR=(0.25,0.5,0.75,1,1.25,1.5,1.75,2,2.5,3,4,5)


def l4_color(b):
    return 'R' if b['close']<b['open'] else 'G' if b['close']>b['open'] else 'D'


def l4_first(b, entry, stop, target, at_open):
    # Marketable limit at a gap below protection is a filled order, not a skipped loss.
    if entry<=stop:
        return entry,'gap_entry'
    # Pessimistic convention for ambiguous daily ordering: SL first.
    if b['low']<=stop:
        return stop,'SL'
    # With an intraday buy, the high may have occurred before entry. The close is known after entry.
    if (at_open and b['high']>=target) or b['close']>=target:
        return target,'TP'
    return None


def l4_later(bars, stop, target, market_open=False):
    if market_open:
        return bars[0]['open'],'market_open'
    for q in bars:
        if q['open']<=stop:return q['open'],'SL_gap'
        if q['open']>=target:return q['open'],'TP_gap'
        if q['low']<=stop:return stop,'SL'
        if q['high']>=target:return target,'TP'
    return bars[-1]['close'],'time'


def l4_metrics():
    # signals, fills, winners, target exits, gross positive, gross negative,
    # conservative cost net, survivors, survivor net, gap fills
    return [0,0,0,0,0.,0.,0.,0,0.,0]


def l4_record(v, fill, out=None, survivor=False):
    v[0]+=1
    if fill is None:return
    e=fill; price,reason=out
    gross=1000*(price/e-1)
    net=gross-2
    conservative=gross-(1000+1000*price/e)*0.0035 # 0.25% commission + 0.10% friction per side scenario
    v[1]+=1;v[2]+=net>0;v[3]+=reason in ('TP','TP_gap')
    v[4]+=max(0,net);v[5]+=max(0,-net);v[6]+=conservative
    v[7]+=survivor;v[8]+=net if survivor else 0;v[9]+=reason=='gap_entry'


def l4_study(bars):
    stats=defaultdict(l4_metrics); counts=Counter(); zones=Counter()
    b=sorted({q['date']:q for q in bars}.values(),key=lambda q:q['date'])
    for i in range(2,len(b)-20):
        a,g,c=b[i-2:i+1]; f=b[i+1]; future=b[i+2:i+21]
        if not '2022-01-01'<=c['date']<='2026-12-31':continue
        if not (a['open']>a['close'] and g['close']>g['open'] and g['open']<a['close']<g['close']<=a['open'] and c['close']>max(c['open'],a['open'])):continue
        split='validation' if c['date']>='2025-01-01' else 'discovery'
        # Avoid letting a discovery trade use validation-period prices.
        if split=='discovery' and future[-1]['date']>='2025-01-01':continue
        col=l4_color(f); counts[(split,col)]+=1
        m=(a['open']+a['close'])/2
        zone='below L1 close' if f['close']<a['close'] else 'lower body' if f['close']<m else 'upper body' if f['close']<=a['open'] else 'above L1 open'
        zones[(split,col,zone)]+=1
        for name,limit in (('L1 Open',a['open']),('L2 Middle',(g['open']+g['close'])/2)):
            stop=g['low']; entry=min(limit,f['open']) if f['low']<=limit else None
            at_open=entry is not None and f['open']<=limit
            # Only L4 may fill. The order expires at the close if it does not fill.
            if entry is not None:
                risk=entry-stop
                initial=l4_first(f,entry,stop,entry+2*risk,at_open)
            else:
                risk=0;initial=None
            for rr in L4_RR:
                key=(split,name,col,'fixed',str(rr))
                if entry is None:l4_record(stats[key],None)
                else:
                    early=l4_first(f,entry,stop,entry+rr*risk,at_open)
                    out=early or l4_later(future,stop,entry+rr*risk)
                    l4_record(stats[key],entry,out,early is None)
            # In dynamic tests original TP is always 2R until L4 closes.
            # Compare only after that close; closed trades retain their actual result.
            for rr in (*L4_RR,'open'):
                key=(split,name,col,'after L4',str(rr))
                if entry is None:l4_record(stats[key],None);continue
                if initial is not None:out=initial
                elif rr=='open':out=l4_later(future,stop,0,market_open=True)
                else:
                    target=entry+rr*risk
                    # If the new target was already exceeded at L4 close, exit at L5 open.
                    out=l4_later(future,stop,target,market_open=f['close']>=target)
                l4_record(stats[key],entry,out,initial is None)
    return stats,counts,zones


def l4_pack(stats,counts,zones):
    def pack(v):
        n,f,w,tp,gross,loss,sens,survivors,surv_net,gap=v
        net=gross-loss
        return dict(signals=n,fills=f,wins=w,tp=tp,fill_pct=round(100*f/n,2) if n else None,
            win_pct=round(100*w/f,2) if f else None,tp_pct=round(100*tp/f,2) if f else None,
            win_all_pct=round(100*w/n,2) if n else None,net=round(net,2),net_per_signal=round(net/n,4) if n else None,
            pf=round(gross/loss,3) if loss else None,sensitivity_net=round(sens,2),survivors=survivors,
            survivor_net=round(surv_net,2),gap_at_entry=gap)
    rules={}
    for (split,entry,color,mode,rr),v in stats.items():
        key=(entry,color,mode,rr)
        row=rules.setdefault(key,dict(entry=entry,color=color,mode=mode,target=rr))
        row[split]=pack(v)
    # Rank by discovery only. Validation remains unchanged, not used in selection.
    rows=sorted(rules.values(),key=lambda r:(r['entry'],r['color'],r['mode'],-(r.get('discovery',{}).get('net_per_signal') or 0)))
    return rows,[dict(period=s,color=c,count=n) for (s,c),n in counts.items()],[dict(period=s,color=c,zone=z,count=n) for (s,c,z),n in zones.items()]


def install_l4(app,universe,history):
    checkpoint=Path('/tmp/klar-edge-l4-one-day-v1.json')
    lock=Lock()
    job=dict(status='idle',done=0,total=0,rows=[],colors=[],zones=[],errors=[])
    try:
        saved=json.loads(checkpoint.read_text())
        if saved.get('status')=='complete':job=saved
    except (OSError,ValueError):pass
    def worker():
        try:
            items,note=universe('SE')
            items=list({x['symbol']:x for x in items if x.get('exchange') in ('OMXSTO','FIRST_NORTH')}.values())
            job.update(total=len(items),note=note,market_counts=dict(Counter(x['exchange'] for x in items)))
            if not items:raise ValueError('Ingen aktielista hämtad')
            aggregate=defaultdict(l4_metrics); counts=Counter();zones=Counter()
            def one(item):return l4_study(history(item,'SE','5y'))
            with ThreadPoolExecutor(max_workers=3) as pool:
                # Small batches limit memory usage of the shared history cache.
                for i in range(0,len(items),18):
                    futures={pool.submit(one,item):item for item in items[i:i+18]}
                    for f in as_completed(futures):
                        try:
                            ss,cc,zz=f.result()
                            for k,v in ss.items():
                                a=aggregate[k]
                                for j,x in enumerate(v):a[j]+=x
                            counts.update(cc);zones.update(zz)
                        except Exception as exc:job['errors'].append(futures[f]['symbol']+': '+str(exc)[:150])
                        job['done']+=1
                    rows,colors,zones_data=l4_pack(aggregate,counts,zones)
                    job.update(rows=rows,colors=colors,zones=zones_data)
                    # No data is retained per position; release historical bar cache between batches.
                    cache=history.__globals__.get('_history_cached')
                    if cache is not None and hasattr(cache,'cache_clear'):cache.cache_clear()
            if not aggregate:raise ValueError('Inga användbara signaler från kurskällan')
            job['status']='complete'
            tmp=checkpoint.with_suffix('.tmp');tmp.write_text(json.dumps(job,ensure_ascii=False),encoding='utf-8');tmp.replace(checkpoint)
        except Exception as exc:job.update(status='error',error=str(exc))
    @app.post('/api/klar-edge-l4/start')
    def l4_start():
        with lock:
            if job['status']!='running':
                job.clear();job.update(status='running',done=0,total=0,rows=[],colors=[],zones=[],errors=[])
                Thread(target=worker,daemon=True).start()
        return dict(status=job['status'])
    @app.get('/api/klar-edge-l4')
    def l4_results():return job
    @app.get('/klar-edge-l4',response_class=HTMLResponse)
    def l4_page():return L4_PAGE


L4_PAGE='''<!doctype html><html lang="sv"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>KLAR EDGE · L4 Only</title><style>
:root{color-scheme:dark;--bg:#101311;--line:#303a34;--muted:#a9b5ad;--green:#73e8a9;--red:#f38c8c}*{box-sizing:border-box}body{background:var(--bg);color:#eaf1ec;font:15px/1.5 system-ui;margin:0}main{max-width:1100px;margin:auto;padding:20px}h1{font-size:clamp(25px,5vw,36px);margin:0}h2{font-size:19px;margin:26px 0 8px}p{color:var(--muted)}button,select{background:#1b2921;border:1px solid var(--line);color:inherit;border-radius:8px;padding:12px;font:inherit}button{background:#295e40;font-weight:650;cursor:pointer}button:disabled{opacity:.6;cursor:default}progress{width:100%;accent-color:var(--green)}.row{display:flex;flex-wrap:wrap;gap:12px;align-items:end}.metric{font-size:26px;font-weight:650;font-variant-numeric:tabular-nums}.small{font-size:13px;color:var(--muted)}.good{color:var(--green)}.bad{color:var(--red)}.scroll{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums}th,td{text-align:right;border-bottom:1px solid var(--line);padding:10px 8px}th:first-child,td:first-child{text-align:left}th{font-size:12px;color:var(--muted)}label{display:grid;gap:4px}a{color:var(--green)}
</style><main><a href="/klar-edge-lab">← EDGE LAB</a><h1>KLAR EDGE · L4 Only</h1><p>Limitköp endast L4. SL = L2 Low. Inga pris- eller positionsgränser.</p><div class="row"><button id="start">STARTA BACKTEST</button><span id="status" class="metric">Väntar</span></div><progress id="progress" value="0" max="1"></progress><p id="coverage" class="small"></p><h2>Förekomst av L4</h2><div id="frequency"></div><h2>Jämför vinstmål</h2><div class="row"><label>Entry<select id="entry"><option>L1 Open</option><option value="L2 Middle">L2 mitt</option></select></label><label>L4<select id="color"><option value="R">Rött</option><option value="G">Grönt</option><option value="D">Doji</option></select></label><label>Regel<select id="mode"><option value="after L4">Ändra TP efter L4</option><option value="fixed">Fast TP från köp</option></select></label></div><p class="small">Ändringsregler har alltid 2R under L4. Endast positioner som fortfarande är öppna efter L4 kan få nytt mål från L5. Rader rangordnas på 2022–2024, inte valideringen.</p><div class="scroll"><table><thead><tr><th>TP</th><th>Köp (test)</th><th>Öppna efter L4 (test)</th><th>TP % (test)</th><th>Netto kr (test)</th><th>Köp (val.)</th><th>TP % (val.)</th><th>Netto kr (val.)</th><th>Mer friktion (val.)</th></tr></thead><tbody id="rows"></tbody></table></div><p id="note" class="small"></p><p class="small">Simulering med 1 000 kr normaliserad position och 2 kr per affär; extra kostnadsscenario 0,35 % per sida. Ambiguösa dagsljus: SL först; köpgap under SL räknas som omedelbar exit vid öppningskurs med kostnader (utfall kan vara sämre i verkligheten). 20 dagars tidsgräns. Oöppnade affärer efter L4 räknas som noll. Ej garanterat komplett historiskt aktieuniversum.</p></main><script>
let data=null;const $=id=>document.getElementById(id);const fmt=x=>x==null?'–':Number(x).toLocaleString('sv-SE',{maximumFractionDigits:2});function render(){if(!data)return;const d=data;const states={idle:'Väntar',running:'Körs',complete:'Färdig',error:'Fel'};$('status').textContent=states[d.status]||d.status;$('start').disabled=d.status==='running';$('progress').max=Math.max(1,d.total);$('progress').value=d.done;$('coverage').textContent=d.done+' / '+d.total+' instrument · '+d.errors.length+' kursdatafel';$('note').textContent=(d.error||'')+' '+(d.note||'');let counts={R:0,G:0,D:0};for(const x of d.colors||[])counts[x.color]+=x.count;let n=Object.values(counts).reduce((a,b)=>a+b,0);$('frequency').textContent='Totalt '+fmt(n)+' signaler | Rött '+fmt(counts.R)+' ('+fmt(n?100*counts.R/n:null)+' %) | Grönt '+fmt(counts.G)+' ('+fmt(n?100*counts.G/n:null)+' %) | Doji '+fmt(counts.D);const rows=(d.rows||[]).filter(r=>r.entry===$('entry').value&&r.color===$('color').value&&r.mode===$('mode').value);$('rows').replaceChildren();for(const r of rows){let a=r.discovery||{},v=r.validation||{};let tr=document.createElement('tr');let cells=[r.target==='open'?'L5 Open':r.target+'R',a.fills,a.survivors,a.tp_pct,a.net,v.fills,v.tp_pct,v.net,v.sensitivity_net];cells.forEach((value,i)=>{let td=document.createElement('td');td.textContent=i===0?value:fmt(value);if([4,7,8].includes(i))td.className=value>0?'good':value<0?'bad':'';tr.appendChild(td)});$('rows').appendChild(tr)}}async function refresh(){try{const r=await fetch('/api/klar-edge-l4');if(!r.ok)throw Error('HTTP '+r.status);data=await r.json();render()}catch(e){$('note').textContent='Anslutningsfel: '+e.message}}$('start').onclick=async()=>{try{const r=await fetch('/api/klar-edge-l4/start',{method:'POST'});if(!r.ok)throw Error('HTTP '+r.status);refresh()}catch(e){$('note').textContent=e.message}};['entry','color','mode'].forEach(id=>$(id).onchange=render);refresh();setInterval(refresh,6000);
</script></html>'''
