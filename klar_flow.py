import math, threading, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

def levels(bars, stop=.005):
    if len(bars)<20:return None
    b=bars[-20:]
    f=min(x["low"] for x in b); t=max(x["high"] for x in b)
    w=t-f
    if w/f<.03:return None
    def touches(key, level):
        ids=[i for i,x in enumerate(b) if abs(x[key]-level)<=w*.12]
        return any(j-i>=3 for i in ids for j in ids)
    if not touches("low",f) or not touches("high",t):return None
    e=f+w*.1; p=t-w*.1; s=f*(1-stop)
    if b[-1]["close"]<e or (p-e)/(e-s)<2:return None
    return dict(floor=f,ceiling=t,entry=e,tp=p,sl=s,rr=(p-e)/(e-s),gain=100*(p/e-1))

def install(app, universe, history):
    from fastapi.responses import FileResponse
    jobs={}
    def work(j,market,backtest):
        try:
            items,note=universe(market);j.update(total=len(items),note=note)
            def one(item):
                bars=history(item,market,"5y" if backtest else "3mo")
                if not backtest:
                    if not (10<=bars[-1]["close"]<=250 if market=="SE" else 5<=bars[-1]["close"]<=20):return []
                    v=levels(bars)
                    return [dict(v,**{k:item.get(k) for k in ("name","ticker","symbol")},date=bars[-1]["date"])] if v else []
                out=[]
                for stop in (.0025,.005,.01,.015):
                    i=20; wins=losses=signals=fills=0; net=positive=negative=0
                    while i<len(bars):
                        v=levels(bars[i-20:i],stop)
                        if not v or not (10<=bars[i-1]["close"]<=250 if market=="SE" else 5<=bars[i-1]["close"]<=20):i+=1;continue
                        signals+=1; x=bars[i]; e=min(v["entry"],x["open"])
                        if x["low"]>v["entry"] or e<=v["sl"]:i+=1;continue
                        fills+=1; risk=e-v["sl"]; k=i
                        while k<len(bars):
                            x=bars[k]
                            if x["low"]<=v["sl"]:r=(min(x["open"],v["sl"])-e)/risk if k>i else -1;break
                            if k>i and x["high"]>=v["tp"]:r=(v["tp"]-e)/risk;break
                            k+=1
                        if k==len(bars):break
                        wins+=r>0;losses+=r<=0;net+=r;positive+=max(r,0);negative+=max(-r,0);i=k+1
                    out.append(dict(stop=stop,signals=signals,fills=fills,wins=wins,losses=losses,net=net,positive=positive,negative=negative))
                return out
            with ThreadPoolExecutor(max_workers=8) as pool:
                for f in as_completed([pool.submit(one,x) for x in items]):
                    try:j["rows"].extend(f.result())
                    except Exception:j["errors"]+=1
                    j["done"]+=1
        except Exception as e:j["note"]=str(e)
        finally:j["finished"]=True
    @app.get("/klar-flow")
    def page():return FileResponse("klar-flow.html")
    @app.post("/api/klar-flow")
    def start(market:str="SE",backtest:bool=False):
        if market not in ("SE","US"):return {"error":"Ogiltig marknad"}
        key=uuid.uuid4().hex;j=jobs[key]=dict(rows=[],done=0,total=0,errors=0,finished=False,note="")
        threading.Thread(target=work,args=(j,market,backtest),daemon=True).start()
        return {"id":key}
    @app.get("/api/klar-flow/{key}")
    def result(key:str):return jobs.get(key,{"finished":True,"rows":[],"note":"Jobb saknas"})
