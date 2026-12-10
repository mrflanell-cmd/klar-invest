import math, threading, uuid
from pathlib import Path
from fastapi import HTTPException
from fastapi.responses import HTMLResponse

def study(bars, mode, risk=150, cap=2500, fee=.0025):
    trades=[]; signals=0; missed=0; ref=None; end=-1
    for j in range(2,len(bars)-1):
        a,b,c=bars[j-2:j+1]
        setup=None
        if mode=="ENTRY":
            if ref and c["high"]>ref["high"]:
                s,t=ref["low"],c["high"]
                setup=((t+2*s)/3,s,t)
                ref=None
            if c["close"]>c["open"]: ref=c
        elif a["close"]<a["open"] and b["close"]>b["open"] and b["open"]<a["close"]<b["close"]<=a["open"] and c["close"]>max(a["open"],b["close"]):
            e,s=a["open"],a["close"];setup=(e,s,e+2*(e-s))
        if not setup or j<=end: continue
        e,s,t=setup
        if not 10<=e<=250 or not s<e<t: continue
        n=math.floor(min(risk/(e-s),cap/(e*(1+fee))))
        if n<1 or (mode=="KLICK" and n*(t-e)<50): continue
        signals+=1
        d=bars[j+1]
        if d["low"]>e: missed+=1;continue
        fill=min(e,d["open"])
        if fill<=s: missed+=1;continue
        last=min(j+30,len(bars)-1); outcome="TIME"; exitprice=bars[last]["close"]; k=last
        for k in range(j+1,last+1):
            x=bars[k]
            if x["low"]<=s:
                exitprice=min(s,x["open"]) if k>j+1 else s;outcome="SL";break
            if x["high"]>=t and (k>j+1 or d["open"]<=e):
                exitprice=max(t,x["open"]) if k>j+1 else t;outcome="TP";break
        else:
            if last==len(bars)-1 and last<j+30: outcome="OPEN"
        end=k
        pnl=n*(exitprice-fill)-n*(exitprice+fill)*fee
        trades.append(dict(signal=c["date"],buy=d["date"],sell=bars[k]["date"],entry=e,fill=fill,sl=s,tp=t,qty=n,outcome=outcome,net=round(pnl,2)))
    return signals,missed,trades

def install(app,universe,history):
    jobs={}
    def worker(job):
        try:
            items,note=universe("SE");items=list({x["symbol"]:x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")}.values())
            job.update(total=len(items),note=note)
            for item in items:
                try:
                    bars=history(item,"SE","5y")
                    for mode in ("ENTRY","KLICK"):
                        s,m,t=study(bars,mode)
                        r=job["results"][mode];r["signals"]+=s;r["missed"]+=m
                        r["trades"].extend(dict(x,symbol=item["symbol"]) for x in t)
                except Exception as exc:job["errors"].append(item["symbol"]+": "+str(exc)[:120])
                job["done"]+=1
            job["status"]="complete"
        except Exception as exc:job.update(status="error",error=str(exc))
    @app.get("/klar-entry",response_class=HTMLResponse)
    def page():return Path(__file__).with_name("klar-entry.html").read_text(encoding="utf-8")
    @app.post("/api/klar-entry")
    def start():
        for key,j in jobs.items():
            if j["status"]=="running":return {"id":key}
        key=uuid.uuid4().hex; jobs.clear()
        job=jobs[key]=dict(status="running",done=0,total=0,errors=[],results={m:dict(signals=0,missed=0,trades=[]) for m in ("ENTRY","KLICK")})
        threading.Thread(target=worker,args=(job,),daemon=True).start()
        return {"id":key}
    @app.get("/api/klar-entry/{key}")
    def result(key:str):
        if key not in jobs:raise HTTPException(404,"Test saknas")
        j=jobs[key]
        return j if j["status"]!="running" else {k:v for k,v in j.items() if k!="results"}
