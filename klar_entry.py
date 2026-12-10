import math, threading, uuid
from pathlib import Path
from fastapi import HTTPException
from fastapi.responses import HTMLResponse

VERSION = "shared-signal-v2"
def signals(bars):
    return [j for j in range(2,len(bars)) if
        (lambda a,b,c: a["close"]<a["open"] and b["close"]>b["open"] and
         b["open"]<a["close"]<b["close"]<=a["open"] and
         c["close"]>max(a["open"],b["close"]))(*bars[j-2:j+1])]

def validate(bars):
    for i,b in enumerate(bars):
        o,h,l,c=(float(b[k]) for k in ("open","high","low","close"))
        if not all(math.isfinite(x) and x>0 for x in (o,h,l,c)) or not l<=min(o,c)<=max(o,c)<=h:
            raise ValueError("Invalid OHLC "+str(b["date"]))
        if i and b["date"]<=bars[i-1]["date"]: raise ValueError("Unsorted or duplicate dates")

def study(bars, raw, mode, validity, stop_kind, pct, risk=150, cap=2500, fee=.0025):
    trades=[]; end=-1; missed=0; filtered=0; busy=0; pending=0; orders=0
    for j in raw:
        if j<=end: busy+=1; continue
        a,b,c=bars[j-2:j+1]
        e=a["open"] if mode=="KLICK" else a["close"]
        s=a["close"] if mode=="KLICK" else (a if stop_kind=="L1" else b)["low"]
        if not 10<=e<=250 or not 0<s<e: filtered+=1; continue
        n=math.floor(min(risk/(e-s),cap/(e*(1+fee))))
        if n<1 or (mode=="KLICK" and n*2*(e-s)<50): filtered+=1; continue
        orders+=1
        f=next((k for k in range(j+1,min(j+validity+1,len(bars))) if bars[k]["low"]<=e),None)
        if f is None:
            end=min(j+validity,len(bars)-1)
            if j+validity>=len(bars): pending+=1
            else: missed+=1
            continue
        d=bars[f]; fill=min(e,d["open"])
        t=e+2*(e-s) if mode=="KLICK" else fill*(1+pct/100)
        outcome="OPEN"; exitprice=None; k=f; ambiguous=False; stop_pending=False
        for k in range(f,len(bars)):
            x=bars[k]
            if stop_pending:
                outcome="SL"; exitprice=x["open"]; break
            if x["high"]>=t:
                if k==f and d["open"]>e: ambiguous=True
                else:
                    outcome="TP"; exitprice=max(t,x["open"]) if k>f else t; break
            if x["close"]<s: stop_pending=True
        end=k
        pnl=None if exitprice is None else round(n*(exitprice-fill)-n*(exitprice+fill)*fee,2)
        trades.append(dict(signal=c["date"],buy=d["date"],sell=bars[k]["date"] if exitprice is not None else None,
            entry=e,fill=fill,sl=s,tp=t,qty=n,outcome=outcome,net=pnl,wait=f-j,holding=k-f,
            buy_ohlc={q:d[q] for q in ("open","high","low","close")},
            color="green" if d["close"]>d["open"] else "red" if d["close"]<d["open"] else "doji",
            close_relative="above" if d["close"]>fill else "below" if d["close"]<fill else "equal",
            ambiguous=ambiguous,stop_pending=stop_pending and outcome=="OPEN"))
    return dict(signals=len(raw),orders=orders,missed=missed,filtered=filtered,busy=busy,pending=pending,trades=trades)

def configs():
    for v in (1,3,5,10):
        yield ("KLICK",v,"C1",0)
        for s in ("L1","L2"):
            for p in range(1,11): yield ("ENTRY",v,s,p)

def self_test():
    def bar(i,o,h,l,c): return dict(date=str(i),open=o,high=h,low=l,close=c)
    bars=[bar(0,100,101,89,90),bar(1,88,99,87,98),bar(2,98,105,97,104),
          bar(3,105,125,89,95),bar(4,94,96,80,85),bar(5,82,84,80,83)]
    validate(bars); raw=signals(bars); assert raw==[2]
    a=study(bars,raw,"KLICK",1,"C1",0); b=study(bars,raw,"ENTRY",1,"L1",10)
    assert a["signals"]==b["signals"]==1
    assert a["trades"][0]["ambiguous"] and a["trades"][0]["outcome"]=="SL"
    assert a["trades"][0]["sell"]=="5" and a["trades"][0]["net"]<0
    assert b["trades"][0]["ambiguous"] and b["trades"][0]["outcome"]=="SL"
    return True

def install(app,universe,history):
    jobs={}
    def worker(job):
        try:
            self_test()
            items,note=universe("SE");items=list({x["symbol"]:x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")}.values())
            job.update(total=len(items),note=note)
            for item in items:
                try:
                    bars=history(item,"SE","5y");validate(bars);raw=signals(bars)
                    for cfg in configs():
                        key="-".join(map(str,cfg)); x=study(bars,raw,*cfg);r=job["results"][key]
                        for k in ("signals","orders","missed","filtered","busy","pending"):r[k]+=x[k]
                        r["trades"].extend(dict(t,symbol=item["symbol"]) for t in x["trades"])
                except Exception as exc:job["errors"].append(item["symbol"]+": "+str(exc)[:160])
                job["done"]+=1
            assert len({r["signals"] for r in job["results"].values()})==1
            job["status"]="complete"
        except Exception as exc:job.update(status="error",error=str(exc))
    @app.get("/klar-entry",response_class=HTMLResponse)
    def page():return Path(__file__).with_name("klar-entry.html").read_text(encoding="utf-8")
    @app.post("/api/klar-entry")
    def start():
        for key,j in jobs.items():
            if j["status"]=="running":return {"id":key}
        key=uuid.uuid4().hex; jobs.clear()
        job=jobs[key]=dict(version=VERSION,status="running",done=0,total=0,errors=[],results={
            "-".join(map(str,c)):dict(signals=0,orders=0,missed=0,filtered=0,busy=0,pending=0,trades=[]) for c in configs()})
        threading.Thread(target=worker,args=(job,),daemon=True).start()
        return {"id":key}
    @app.get("/api/klar-entry/{key}")
    def result(key:str):
        if key not in jobs:raise HTTPException(404,"Test saknas")
        j=jobs[key]
        return j if j["status"]!="running" else {k:v for k,v in j.items() if k!="results"}
