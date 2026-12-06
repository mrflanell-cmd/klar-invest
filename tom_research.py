"""TOMS research V2. Separate from production screening. All times Stockholm."""
import datetime as dt
import json
import math
import threading
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from statistics import median
from zoneinfo import ZoneInfo
import requests
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pathlib import Path
import tempfile

TZ=ZoneInfo("Europe/Stockholm")
RR=(1,1.5,2,2.5,3,4,5)
JOBS={}
STORE=Path(tempfile.gettempdir())/'tom_research_v2'
STORE.mkdir(exist_ok=True)
LOCK=threading.Lock()

def colour(o,c):
    return "G" if c>o else "R" if c<o else "D"

def history(item):
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(item["symbol"],safe="")
    r=requests.get(url,params={"range":"730d","interval":"60m","includePrePost":"false"},headers={"User-Agent":"Mozilla/5.0"},timeout=25)
    r.raise_for_status()
    d=(r.json().get("chart",{}).get("result") or [None])[0]
    if not d or d.get("meta",{}).get("currency")!="SEK": raise ValueError("Ingen SEK-timhistorik")
    q=d["indicators"]["quote"][0]; days=defaultdict(list); now=dt.datetime.now(TZ)
    for i,t in enumerate(d.get("timestamp",[])):
        s=dt.datetime.fromtimestamp(t,TZ)
        if s.weekday()>=5 or not (dt.time(9)<=s.time()<dt.time(17,30)): continue
        if s+dt.timedelta(hours=1)>now: continue
        v=[q[k][i] for k in ("open","high","low","close")]
        if any(x is None or not math.isfinite(x) or x<=0 for x in v): continue
        o,h,l,c=v
        if h<max(o,c) or l>min(o,c): continue
        vol=(q.get("volume") or [None]*len(q["open"]))[i]
        days[s.date()].append((s,o,h,l,c,vol))
    bars=[]; hours=[]; daily=[]
    for day,raw in sorted(days.items()):
        raw=sorted(raw,key=lambda x:x[0]); daystart=len(hours)
        hours.extend(raw)
        prev=daily[-1] if daily else None
        ma={str(n):sum(z[3] for z in daily[-n:])/n if len(daily)>=n else None for n in (20,50,100,200)}
        for start in (9,13):
            rows=[(j,x) for j,x in enumerate(raw) if start<=x[0].hour<start+4]
            if len(rows)!=4 or [x[1][0].hour for x in rows]!=list(range(start,start+4)): continue
            if len({x[1][0].minute for x in rows})!=1 or rows[0][1][0].minute!=0: continue
            z=[x[1] for x in rows]; prefix=raw[:rows[-1][0]+1]
            o,h,l,c=z[0][1],max(x[2] for x in z),min(x[3] for x in z),z[-1][4]
            v=sum(x[5] for x in z) if all(x[5] is not None for x in z) else None
            bars.append(dict(t=z[0][0],end=daystart+rows[-1][0],o=o,h=h,l=l,c=c,v=v,
                daily=colour(prefix[0][1],c),prev=colour(prev[0],prev[3]) if prev else "?",
                daily_sweep=bool(prev and min(x[3] for x in prefix)<prev[2]),
                ma={n:("above" if c>m else "below") if m is not None else "?" for n,m in ma.items()},
                trend=("up" if ma["20"]>ma["50"] else "down") if ma["20"] is not None and ma["50"] is not None else "?"))
        # Prior daily context uses all available completed regular-session observations, including 17:00 bar.
        if len(raw)>=8 and day<now.date():
            daily.append((raw[0][1],max(x[2] for x in raw),min(x[3] for x in raw),raw[-1][4]))
    return bars,hours

def find_fill(hours,end,entry,stop,next_day):
    day=hours[end][0].date(); seen=set()
    for j in range(end+1,len(hours)):
        t,o,h,l,c,v=hours[j]; d=t.date()
        if d==day and next_day: continue
        seen.add(d)
        if len(seen)>5: break
        if l<=entry:
            price=min(o,entry)
            if price<=stop: return ("GAP",j,price)
            return ("FILLED",j,price)
    return ("NO_FILL",None,None)

def simulate(hours,fill,entry,stop,tp):
    state,j,price=fill
    if state!="FILLED": return [state,None,None,None,None,None]
    risk=entry-stop
    if risk<=0 or tp<=price: return ["INVALID",None,None,None,None,None]
    mfe=0.; mae=0.
    # Up to 160 available hourly observations, approximately 20 sessions.
    for k in range(j,min(j+160,len(hours))):
        t,o,h,l,c,v=hours[k]
        intrabar=(k==j and o>entry)
        if k>j and o<=stop: return ["SL",round((o-price)/risk,5),k-j,mfe,mae,t.isoformat()]
        if k>j and o>=tp: return ["TP",round((o-price)/risk,5),k-j,mfe,mae,t.isoformat()]
        sl=l<=stop; win=h>=tp
        # A high in the limit-fill hour can precede the fill. Never count that as a definite win.
        if win and (sl or intrabar):
            return ["AMBIG",round((stop-price)/risk,5),k-j,mfe,mae,t.isoformat()]
        if not intrabar: mfe=max(mfe,(h-price)/risk)
        mae=min(mae,(l-price)/risk)
        if sl: return ["SL",round((stop-price)/risk,5),k-j,mfe,mae,t.isoformat()]
        if win: return ["TP",round((tp-price)/risk,5),k-j,mfe,mae,t.isoformat()]
    k=min(j+159,len(hours)-1)
    return ["TIME" if k==j+159 else "OPEN",round((hours[k][4]-price)/risk,5),k-j,mfe,mae,hours[k][0].isoformat()]

def binval(x,edges):
    if x is None: return "?"
    for edge in edges:
        if x<edge:return "<"+str(edge)
    return ">="+str(edges[-1])

def study(item):
    bars,hours=history(item); result=[]
    for i in range(1,len(bars)):
        a,b=bars[i-1:i+1]
        top=max(a["o"],a["c"]); stop=b["l"]
        if not(stop<a["l"] and b["c"]>top): continue
        risk=top-stop
        if risk<=0: continue
        vols=[x["v"] for x in bars[max(0,i-20):i] if x["v"] is not None and x["v"]>0]
        vr=b["v"]/median(vols) if b["v"] is not None and vols else None
        body=abs(b["c"]-b["o"]); span=b["h"]-b["l"]
        rp=100*risk/top
        tags={"colors":colour(a["o"],a["c"])+colour(b["o"],b["c"]),
            "daily":b["daily"],"previous_daily":b["prev"],"trend":b["trend"],
            "daily_sweep":str(b["daily_sweep"]),"open": "above_high" if b["o"]>a["h"] else "above_body" if b["o"]>top else "at_or_below_body",
            "close":"above_high" if b["c"]>a["h"] else "above_body_only",
            "sweep_depth":binval(100*(a["l"]-stop)/top,[.25,.5,1,2]),
            "wick_share":binval(100*(min(b["o"],b["c"])-stop)/span if span else None,[25,50,75]),
            "first_size":binval(100*(a["h"]-a["l"])/top,[1,2,4,8]),
            "risk":binval(rp,[.5,1,2,3,5,10]),
            "price":binval(top,[5,10,25,50,100,250]),
            "weekday":str(b["t"].weekday()+1),"block":b["t"].strftime("%H:%M"),
            "volume":binval(vr,[.5,1,1.5,2,3]),"year":str(b["t"].year)}
        tags.update({"SMA"+n:v for n,v in b["ma"].items()})
        tags["colors_daily"]=tags["colors"]+"/"+tags["daily"]
        tags["validation"]="2026" if b["t"].year>=2026 else "pre2026"
        tags["strict_open"]=str(b["o"]>top and min(b["o"],b["c"])>stop)
        outcomes={}
        for name,entry,next_day,rrs in (("body_next",top,True,RR),("high_next",a["h"],True,(2,)),("mid_next",(b["o"]+b["c"])/2,True,(2,)),("body_direct",top,False,(2,))):
            if entry<=stop:continue
            f=find_fill(hours,b["end"],entry,stop,next_day)
            for rr in rrs:
                outcomes[name+"_"+str(rr)]=simulate(hours,f,entry,stop,entry+rr*(entry-stop))
        # Historical target levels. Only levels known before the swept candle; below-entry levels are logged separately.
        f=find_fill(hours,b["end"],top,stop,True)
        historical={}
        for n in (2,5,10,13,15,20,34,50,78):
            if i-n<0:continue
            z=bars[i-n]
            for field in ("o","h","c"):
                target=z[field]; key=str(n)+"_"+field
                if target>top:
                    historical[key]=simulate(hours,f,top,stop,target)
                else:
                    # For a lower historical level: did it get hit before 2R? Treat the level as a diagnostic barrier, not a buy signal.
                    if f[0]=="FILLED" and target<f[2]:
                        historical[key+"_below"]=simulate(hours,f,top,target,top+2*risk)
        result.append(dict(symbol=item["symbol"],signal=b["t"].isoformat(),entry=round(top,6),stop=round(stop,6),risk_pct=round(rp,4),
            first=[a[k] for k in ("o","h","l","c","v")],sweep=[b[k] for k in ("o","h","l","c","v")],tags=tags,outcomes=outcomes,historical=historical))
    return result

def summarize(records,group,variant,history=False):
    buckets=defaultdict(list)
    for x in records:
        v=(x["historical"] if history else x["outcomes"]).get(variant)
        if v is not None: buckets[x["tags"].get(group,"all")].append((x["signal"],v))
    rows=[]
    for key,vals in sorted(buckets.items()):
        counts=defaultdict(int); net=gp=gl=0.; times=[]; equity=peak=dd=0.; resolved=0; settled=[]
        for signal,v in vals:
            state,r,bars,mfe,mae,exit_time=v; counts[state]+=1
            if state in ("TP","SL","TIME","AMBIG") and r is not None:
                # AMBIG is conservatively counted at the recorded stop; OPEN is separately reported.
                net+=r; gp+=max(r,0); gl+=max(-r,0); settled.append((exit_time or signal,r))
                if state=="TP":times.append(bars)
            if state in ("TP","SL"):resolved+=1
        for _,r in sorted(settled):
            equity+=r; peak=max(peak,equity); dd=max(dd,peak-equity)
        filled=sum(counts[s] for s in ("TP","SL","TIME","AMBIG","OPEN"))
        rows.append(dict(group=key,signals=len(vals),filled=filled,fill_pct=round(100*filled/len(vals),2),
            wins=counts["TP"],losses=counts["SL"],ambig=counts["AMBIG"],timeout=counts["TIME"],open=counts["OPEN"],gap=counts["GAP"],no_fill=counts["NO_FILL"],
            winrate=round(100*counts["TP"]/resolved,2) if resolved else None,net_r=round(net,3),avg_r=round(net/len(settled),4) if settled else None,
            pf=round(gp/gl,3) if gl else None,dd_r=round(dd,3),avg_hours=round(sum(times)/len(times),2) if times else None))
    return rows

GROUPS=["all","colors","colors_daily","daily","previous_daily","trend","daily_sweep","open","close","strict_open","sweep_depth","wick_share","first_size","risk","price","weekday","block","volume","SMA20","SMA50","SMA100","SMA200","year","validation"]
def worker(job,universe):
    try:
        items,note=universe("SE"); items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures={pool.submit(study,x):x for x in items}
            for f in as_completed(futures):
                try:
                    records=f.result()
                    with open(job["path"],"a",encoding="utf-8") as out:
                        for row in records:out.write(json.dumps(row,separators=(",",":"))+"\n")
                    job["signals"]+=len(records)
                except Exception as e:job["errors"].append(futures[f]["symbol"]+": "+str(e)[:180])
                job["done"]+=1
                del futures[f]
        job.update(status="complete")
    except Exception as e:job.update(status="error",error=str(e))

def install(app,universe):
    @app.get("/tom-4h-research",response_class=HTMLResponse)
    def research_page():return PAGE
    @app.post("/api/tom-4h-research")
    def start():
        with LOCK:
            for k,v in JOBS.items():
                if v["status"]=="running":return {"id":k}
            for old in JOBS.values():Path(old["path"]).unlink(missing_ok=True)
            JOBS.clear()
            k=uuid.uuid4().hex; path=STORE/(k+".jsonl"); path.touch()
            job=JOBS[k]=dict(status="running",total=0,done=0,errors=[],signals=0,path=str(path))
            threading.Thread(target=worker,args=(job,universe),daemon=True).start()
            return {"id":k}
    @app.get("/api/tom-4h-research/latest")
    def latest():
        return {"id":next(reversed(JOBS),None)}
    @app.get("/api/tom-4h-research/{key}")
    def status(key:str):
        j=JOBS.get(key)
        if j is None:raise HTTPException(404,"Jobb saknas eller servern har startat om")
        return {**{k:v for k,v in j.items() if k not in ("path","errors")},"errors":len(j["errors"])}
    @app.get("/api/tom-4h-research/{key}/summary")
    def summary(key:str,group:str="colors",variant:str="body_next_2",history:bool=False):
        j=JOBS.get(key)
        if not j or j["status"]!="complete":raise HTTPException(409,"Backtestet är inte klart")
        if group not in GROUPS:raise HTTPException(400,"Okänt filter")
        with open(j["path"],encoding="utf-8") as source:
            return summarize((json.loads(line) for line in source),group,variant,history)
    @app.get("/api/tom-4h-research/{key}/download")
    def download(key:str):
        j=JOBS.get(key)
        if not j or j["status"]!="complete":raise HTTPException(409,"Backtestet är inte klart")
        def stream():
            yield json.dumps({k:v for k,v in j.items() if k!="path"},ensure_ascii=False)[:-1]+',"records":['
            with open(j["path"],encoding="utf-8") as source:
                for i,line in enumerate(source):yield ("," if i else "")+line.strip()
            yield "]}"
        return StreamingResponse(stream(),media_type="application/json",headers={"Content-Disposition":"attachment; filename=tom-4h-research-v2.json"})

PAGE="""<!doctype html><html lang="sv"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>TOMS 4H – Research V2</title><style>
*{box-sizing:border-box}body{background:#080c10;color:#e8efed;font:15px system-ui;margin:0}main{max-width:1200px;margin:auto;padding:16px}section{background:#10171d;border:1px solid #29373f;border-radius:14px;padding:15px;margin:12px 0}button,select,a{background:#182229;color:inherit;border:1px solid #34444c;padding:10px;border-radius:8px}a{text-decoration:none}.g{color:#56d6a9}.r{color:#ff737d}progress{width:100%;accent-color:#56d6a9}table{border-collapse:collapse;width:100%;white-space:nowrap}td,th{padding:9px;border-bottom:1px solid #29373f;text-align:right}td:first-child,th:first-child{text-align:left}small,p{line-height:1.5}.scroll{overflow:auto}select{max-width:100%}label{display:inline-block;margin:5px}
</style><main><a href="/">Scanner</a> <a href="/tom-4h-backtest">Gamla backtestet</a><section><h1>TOMS 4H <span class="g">FORSKNING 2.0</span></h1><p>Alla färgkombinationer · kropp/veke · Daily vid signaltid · timdata för orderföljd · 1–5R · alternativa entries · historiska prisnivåer.</p><button id="start">Starta nytt backtest</button> <a id="download" hidden>JSON-export</a><p id="status">Ansluter…</p><progress id="progress" max="100" value="0"></progress><p><small>Serverbaserat. Kan återanslutas så länge servern inte startas om. Ladda ner resultatet när det är klart. AMBIG räknas konservativt som SL i netto/PF. Öppna trades och gap under stop vid entry särredovisas. Inga kostnader eller kapitalbegränsningar. Daily byggs av tillgängliga timobservationer; 17–17.30 kan saknas.</small></p></section><section><h2>Jämför frågorna</h2><label>Grupp <select id="group"></select></label><label>Variant <select id="variant"></select></label><label><input id="historic" type="checkbox"> Historiskt mål</label><div class="scroll"><table><thead><tr><th>Grupp</th><th>Signaler</th><th>Fyllda %</th><th>TP</th><th>SL</th><th>AMBIG</th><th>TIME</th><th>Öppna</th><th>Gap</th><th>Ej fyllda</th><th>Win%</th><th>PF</th><th>Net R</th><th>R/trade</th><th>DD R*</th><th>Timljus till TP</th></tr></thead><tbody id="rows"></tbody></table></div><p><small>* Drawdown på utfallsserien sorterad efter exit, inte en portföljsimulering. Winrate använder endast entydig TP/SL. PF inkluderar tidsavslut och konservativ AMBIG. År 2026 är separat historisk kontroll, inte ett tidigare osynligt test. Historiska mål under köp mäter träff mot 2R, inte faktisk handelsstrategi.</small></p></section></main><script>
const $=id=>document.getElementById(id);let key=null,ready=false,timer=null;
const groups={all:"Totalt",colors:"Färger R/G/D",colors_daily:"Färger + Daily",daily:"Daily vid signal",previous_daily:"Föregående Daily",trend:"Daily SMA20/50 trend",daily_sweep:"Daily svep",open:"Svepets öppning",close:"Stängning kropp/veke",strict_open:"Öppning över kropp",sweep_depth:"Svepdjup %",wick_share:"Nedre veke %",first_size:"Första ljusets storlek %",risk:"Stopavstånd %",price:"Pris",weekday:"Veckodag (1=mån)",block:"4H starttid",volume:"Relativ volym",SMA20:"SMA20",SMA50:"SMA50",SMA100:"SMA100",SMA200:"SMA200",year:"År",validation:"Periodkontroll"};
for(const [v,t] of Object.entries(groups))$('group').add(new Option(t,v));$('group').value='colors';
function variants(){let s=$('variant');s.replaceChildren();if($('historic').checked){for(let n of [2,5,10,13,15,20,34,50,78])for(let f of ['o','h','c'])for(let b of ['', '_below'])s.add(new Option(n+' ljus bakåt '+f+(b?' under köp':' över köp'),n+'_'+f+b));}else{for(let r of [1,1.5,2,2.5,3,4,5])s.add(new Option(r+'R kropp nästa dag','body_next_'+r));for(let [n,v] of [['High nästa dag','high_next_2'],['Halva svepkroppen','mid_next_2'],['Direkt efter signal','body_direct_2']])s.add(new Option(n+' 2R',v));s.value='body_next_2';}draw()}
async function draw(){if(!ready)return;try{let q=new URLSearchParams({group:$('group').value,variant:$('variant').value,history:$('historic').checked});let r=await fetch('/api/tom-4h-research/'+key+'/summary?'+q);if(!r.ok)throw Error(r.status);let rows=await r.json();$('rows').replaceChildren();for(let x of rows){let tr=document.createElement('tr');for(let k of ['group','signals','fill_pct','wins','losses','ambig','timeout','open','gap','no_fill','winrate','pf','net_r','avg_r','dd_r','avg_hours']){let td=document.createElement('td');td.textContent=x[k]??'–';if(k==='net_r')td.className=x[k]>=0?'g':'r';tr.append(td)}$('rows').append(tr)}}catch(e){$('status').textContent='Resultatfel: '+e.message}}
async function poll(){clearTimeout(timer);if(!key)return;try{let r=await fetch('/api/tom-4h-research/'+key);if(!r.ok)throw Error(r.status);let d=await r.json();$('progress').value=d.total?100*d.done/d.total:0;$('status').textContent=d.status+' · '+d.done+'/'+d.total+' instrument · '+d.signals+' signaler · '+d.errors+' datafel'+(d.error?' · '+d.error:'');$('start').disabled=d.status==='running';if(d.status==='complete'){ready=true;$('download').hidden=false;$('download').href='/api/tom-4h-research/'+key+'/download';draw()}else if(d.status==='running')timer=setTimeout(poll,3000)}catch(e){$('status').textContent='Kontaktfel: '+e.message+' · försök igen genom att ladda om';$('start').disabled=false}}
$('start').onclick=async()=>{try{$('start').disabled=true;ready=false;$('download').hidden=true;$('rows').replaceChildren();let r=await fetch('/api/tom-4h-research',{method:'POST'});if(!r.ok)throw Error(r.status);key=(await r.json()).id;poll()}catch(e){$('status').textContent=e.message;$('start').disabled=false}};
$('historic').onchange=variants;$('group').onchange=draw;$('variant').onchange=draw;variants();fetch('/api/tom-4h-research/latest').then(r=>r.json()).then(d=>{key=d.id;if(key)poll();else $('status').textContent='Redo att starta'}).catch(()=>{$('status').textContent='Kunde inte återansluta'});
</script></html>"""
