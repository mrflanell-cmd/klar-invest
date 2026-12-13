from statistics import median, mean
from fastapi.responses import HTMLResponse
from fastapi import HTTPException
import threading, json, os
from pathlib import Path

def study(bars):
    out=[]
    for j in range(50,len(bars)-20):
        a,b,c=bars[j-3:j]
        e,s=a["open"],a["close"]
        if not (10<=e<=250 and s<e and b["open"]<s and (e+s)/2<b["close"]<=e and c["close"]>max(e,b["close"])): continue
        abc=("A" if c["open"]<e else "B" if c["low"]<=e else "C") if c["close"]>a["high"] else "Baseline only"
        m20=mean(x["close"] for x in bars[j-20:j])
        m50=mean(x["close"] for x in bars[j-50:j])
        row=dict(date=str(c["date"]),group=abc,color="Grön" if c["close"]>c["open"] else "Röd" if c["close"]<c["open"] else "Doji",sma=("Över" if c["close"]>m20 else "Under")+" 20 / "+("Över" if c["close"]>m50 else "Under")+" 50",filled=False)
        out.append(row)
        d=bars[j]
        if d["low"]>e: continue
        fill=min(e,d["open"]); risk=e-s
        row.update(filled=True,entry=fill,sl=s,tp=e+2*risk)
        for n in (5,10,20):
            highs=[x["high"] for x in bars[j+1:j+n]]
            if d["open"]<=e: highs.append(d["high"])
            row["mfe"+str(n)]=max(0,(max(highs)-fill)/risk)
        for target in (1,2,3,4,5):
            tp=e+target*risk
            result=None
            for k in range(j,j+20):
                x=bars[k]
                if x["high"]>=tp:
                    if k==j and d["open"]>e: break
                    result=(max(tp,x["open"] if k>j else tp)-fill)/risk; break
                if x["close"]<=s:
                    result=(bars[k+1]["open"]-fill)/risk; break
            else: result=(bars[j+19]["close"]-fill)/risk
            row["r"+str(target)]=result
    return out

def install(app,universe,history):
    path=Path(os.environ.get("ABC_STATE_PATH","/tmp/klar-abc.json"))
    lock=threading.Lock()
    try: job=json.loads(path.read_text())
    except Exception: job=dict(status="idle",done=[],rows=[],errors=[],total=0)
    if job["status"]=="running": job["status"]="paused"
    def save():
        tmp=path.with_suffix(".tmp"); tmp.write_text(json.dumps(job,ensure_ascii=False)); tmp.replace(path)
    def worker():
        try:
            items,note=universe("SE")
            items=list({x["symbol"]:x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")}.values())
            with lock: job.update(total=len(items),note=note); save()
            for x in items:
                with lock:
                    if job["status"]!="running": return
                    if x["symbol"] in job["done"]: continue
                try: rows=[dict(z,symbol=x["symbol"]) for z in study(history(x,"SE","5y"))]; error=None
                except Exception as exc: rows=[]; error=x["symbol"]+": "+str(exc)[:150]
                with lock:
                    job["rows"].extend(rows); job["done"].append(x["symbol"])
                    if error: job["errors"].append(error)
                    save()
            with lock: job["status"]="complete"; save()
        except Exception as exc:
            with lock: job.update(status="error",error=str(exc)); save()
    thread=None
    @app.post("/api/klar-abc/start")
    def start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive(): return {"status":job["status"]}
            if job["status"]=="complete": return {"status":"complete"}
            job["status"]="running"; save()
            thread=threading.Thread(target=worker,daemon=True); thread.start()
            return {"status":"running"}
    @app.post("/api/klar-abc/pause")
    def pause():
        with lock: job["status"]="paused"; save()
        return {"status":"paused"}
    @app.get("/api/klar-abc")
    def result():
        with lock: return json.loads(json.dumps(job))
    @app.get("/klar-abc",response_class=HTMLResponse)
    def page(): return Path(__file__).with_name("klar-abc.html").read_text(encoding="utf-8")
