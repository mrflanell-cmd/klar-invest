from fastapi.responses import HTMLResponse
from fastapi import HTTPException
import threading, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

def study(bars):
    rows=[]
    for j in range(3,len(bars)):
        a,b,c=bars[j-3:j]
        e,s=a["open"],a["close"]
        if not (10<=e<=250 and s<e and b["open"]<s<b["close"]<=e and c["close"]>max(e,b["close"])): continue
        d=bars[j]
        if d["low"]>e: continue
        fill=min(e,d["open"])
        risk=e-s
        tp=e+2*risk
        color="Röd" if d["close"]<d["open"] else "Grön" if d["close"]>d["open"] else "Doji"
        side="Under" if d["close"]<fill else "Över" if d["close"]>fill else "Lika"
        outcome="Öppen"; r=None; days=None
        for k in range(j,len(bars)):
            x=bars[k]
            if k==j and d["open"]>e and x["high"]>=tp:
                outcome="Oklar intradag"; break
            if x["high"]>=tp:
                outcome="TP"; r=(max(tp,x["open"] if k>j else tp)-fill)/risk; days=k-j+1; break
            if x["close"]<=s:
                if k+1<len(bars):
                    outcome="SL"; r=(bars[k+1]["open"]-fill)/risk; days=k-j+1
                else: outcome="SL väntar på öppning"
                break
        rows.append(dict(date=d["date"],color=color,side=side,outcome=outcome,r=r,days=days,entry=fill,tp=tp,sl=s))
    return rows

def install(app,universe,history):
    jobs={}
    def worker(job):
        try:
            items,note=universe("SE")
            items=list({x["symbol"]:x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")}.values())
            job.update(total=len(items),note=note)
            def one(x):
                return [dict(z,symbol=x["symbol"]) for z in study(history(x,"SE","5y"))]
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures={pool.submit(one,x):x for x in items}
                for f in as_completed(futures):
                    try: job["rows"].extend(f.result())
                    except Exception as exc: job["errors"].append(futures[f]["symbol"]+": "+str(exc)[:150])
                    job["done"]+=1
            job["status"]="complete"
        except Exception as exc: job.update(status="error",error=str(exc))
    @app.post("/api/klar-buyday")
    def start():
        for key,j in jobs.items():
            if j["status"]=="running": return {"id":key}
        jobs.clear()
        key=uuid.uuid4().hex
        job=jobs[key]=dict(status="running",total=0,done=0,rows=[],errors=[])
        threading.Thread(target=worker,args=(job,),daemon=True).start()
        return {"id":key}
    @app.get("/api/klar-buyday/{key}")
    def result(key:str):
        if key not in jobs: raise HTTPException(404,"Test saknas")
        return jobs[key]
    @app.get("/klar-buyday",response_class=HTMLResponse)
    def page():
        from pathlib import Path
        return Path(__file__).with_name("klar-buyday.html").read_text(encoding="utf-8")
