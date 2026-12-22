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
