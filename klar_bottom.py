import threading, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi.responses import HTMLResponse
from fastapi import HTTPException

def signal(a,b,c,reverse=False):
    o,x=a["open"],a["close"]
    if reverse:
        return x>o and b["open"]>x and o<=b["close"]<x and b["close"]<b["open"] and c["close"]<min(o,b["close"],c["open"])
    return x<o and b["open"]<x and x<b["close"]<=o and b["close"]>b["open"] and c["close"]>max(o,b["close"],c["open"])

def simulate(bars, reverse):
    trades=[]; pending=None; pos=None; signals=0
    for i,b in enumerate(bars):
        if pos is None and pending:
            if i>pending["expires"]: pending=None
            elif b["low"]<=pending["entry"]:
                entry=min(b["open"],pending["entry"])
                stop=entry*.95 if reverse else pending["stop"]
                if entry>stop:
                    pos=dict(entry=entry,stop=stop,target=None if reverse else pending["target"],start=i,date=b["date"])
                pending=None
        if pos:
            stop=pos["stop"]; target=pos["target"]; price=None
            if b["open"]<=stop: price=b["open"]
            elif b["low"]<=stop: price=stop
            elif target is not None and i>pos["start"] and b["high"]>=target: price=max(target,b["open"])
            if price is not None:
                trades.append(dict(date=pos["date"],exit_date=b["date"],r=(price-pos["entry"])/(pos["entry"]-stop),days=i-pos["start"],entry=pos["entry"],exit=price))
                pos=None
            elif reverse and i>=2 and pos["target"] is None and signal(*bars[i-2:i+1]):
                pos["target"]=b["close"]*1.015
        if i>=2 and pos is None and pending is None and signal(*bars[i-2:i+1],reverse):
            a=bars[i-2]; o=a["open"]; c=a["close"]; risk=abs(o-c)
            if not 10<=b["close"]<=250 or (not reverse and risk/o<.013): continue
            entry=o-1.5*risk if reverse else o
            if entry<=0: continue
            signals+=1
            pending=dict(entry=entry,stop=c,target=o+2*risk,expires=i+5)
    return trades,signals,int(pos is not None),int(pending is not None)

def install(app,universe,history):
    jobs={}
    def worker(job):
        try:
            items,note=universe("SE")
            items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
            job.update(total=len(items),note=note)
            results=[[],[]]; counts=[[0,0,0],[0,0,0]]
            def one(item):
                bars=history(item,"SE","5y")
                hits=[]
                if len(bars)>=3 and signal(*bars[-3:],True) and 10<=bars[-1]["close"]<=250:
                    a=bars[-3]; e=a["open"]-1.5*(a["close"]-a["open"])
                    if e>0: hits.append(dict(ticker=item["ticker"],date=bars[-1]["date"],entry=round(e,4),stop=round(e*.95,4),tv="https://www.tradingview.com/chart/?symbol=OMXSTO:"+item["ticker"],avanza="https://www.avanza.se/sok.html?query="+item["ticker"]))
                return item, [simulate(bars,v) for v in (False,True)],hits
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures={pool.submit(one,x):x for x in items}
                for f in as_completed(futures):
                    try:
                        item,rs,hits=f.result(); job["hits"].extend(hits)
                        for k,(tr,n,op,pend) in enumerate(rs):
                            results[k].extend(dict(t,symbol=item["ticker"]) for t in tr)
                            for j,v in enumerate((n,op,pend)): counts[k][j]+=v
                    except Exception as e: job["errors"].append(futures[f]["ticker"]+": "+str(e)[:100])
                    job["done"]+=1
            rows=[]
            for k,tr in enumerate(results):
                tr.sort(key=lambda t:t["exit_date"]); n=len(tr); wins=sum(t["r"]>0 for t in tr); gain=sum(max(0,t["r"]) for t in tr); loss=-sum(min(0,t["r"]) for t in tr)
                equity=peak=dd=0
                for t in tr:
                    equity+=t["r"]; peak=max(peak,equity); dd=max(dd,peak-equity)
                rows.append(dict(method=["KLAR KLICK","KLAR BOTTENKÖP"][k],trades=n,signals=counts[k][0],open=counts[k][1],pending=counts[k][2],wins=wins,winrate=round(100*wins/n,2) if n else None,net_r=round(gain-loss,2),profit_factor=round(gain/loss,3) if loss else None,drawdown_r=round(dd,2),avg_days=round(sum(t["days"] for t in tr)/n,2) if n else None))
            job.update(status="complete",rows=rows,trades=results)
        except Exception as e: job.update(status="error",error=str(e))
    @app.post("/api/klar-bottom")
    def start():
        for key,j in jobs.items():
            if j["status"]=="running": return {"id":key}
        key=uuid.uuid4().hex; job=jobs[key]=dict(status="running",total=0,done=0,errors=[],hits=[],rows=[])
        threading.Thread(target=worker,args=(job,),daemon=True).start()
        return {"id":key}
    @app.get("/api/klar-bottom/{key}")
    def result(key:str):
        if key not in jobs: raise HTTPException(404,"Test saknas")
        return jobs[key]
    @app.get("/klar-bottom",response_class=HTMLResponse)
    def page():
        return """<!doctype html><html lang="sv"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>KLAR BOTTENKÖP</title><style>body{background:#171d1b;color:#eee;font:16px system-ui;max-width:850px;margin:auto;padding:20px}button,a{color:#b7d9bb}button{background:#293a30;padding:15px;border:1px solid #789;border-radius:12px}section{background:#25302a;padding:15px;margin:12px 0;border-radius:12px}pre{white-space:pre-wrap}progress{width:100%}</style><a href="/">← KLAR INVEST</a><h1>KLAR BOTTENKÖP</h1><p>Dark Cloud Cover → köp −1,5R → SL −5 % → bekräftad Piercing → sälj +1,5 % från bekräftelsens stängning.</p><p>Fem års dagshistorik, Sverige 10–250 kr, order giltig fem handelsdagar, en position per aktie och metod. SL först vid osäker intradagsordning. Inga avgifter, ingen kapitalbegränsning. Öppna positioner redovisas separat. Nuvarande aktieuniversum.</p><button id="go">Sök och jämför med KLAR KLICK</button><p id="status"></p><progress id="progress" value="0" max="1"></progress><div id="rows"></div><h2>Senaste signaler</h2><div id="hits"></div><button id="download" hidden>Exportera JSON</button><script>
let data;const el=id=>document.getElementById(id);function add(parent,txt){let p=document.createElement('p');p.textContent=txt;parent.append(p)}
el('go').onclick=async()=>{el('go').disabled=true;try{let r=await fetch('/api/klar-bottom',{method:'POST'});if(!r.ok)throw Error(r.status);let {id}=await r.json();while(true){let q=await fetch('/api/klar-bottom/'+id);if(!q.ok)throw Error(q.status);data=await q.json();el('status').textContent=data.status+' '+data.done+'/'+data.total+' | Datafel: '+data.errors.length;el('progress').max=data.total||1;el('progress').value=data.done;el('hits').replaceChildren();for(let h of data.hits){let s=document.createElement('section');add(s,h.ticker+' '+h.date+' | Köp '+h.entry+' | SL '+h.stop);for(let [name,url] of [['TradingView',h.tv],['Avanza',h.avanza]]){let a=document.createElement('a');a.href=url;a.textContent=name+' ';a.target='_blank';s.append(a)}el('hits').append(s)}if(data.status!=='running')break;await new Promise(r=>setTimeout(r,2000))}el('rows').replaceChildren();for(let row of data.rows){let s=document.createElement('section');for(let [k,v] of Object.entries(row))add(s,k+': '+(v??'—'));el('rows').append(s)}if(data.error)add(el('rows'),data.error);el('download').hidden=false}catch(e){el('status').textContent=String(e)}finally{el('go').disabled=false}};
el('download').onclick=()=>{let a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(data)],{type:'application/json'}));a.download='klar-bottom.json';a.click();URL.revokeObjectURL(a.href)};
</script></html>"""
