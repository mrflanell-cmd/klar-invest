"""20-session breakout 2R simulation; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from statistics import median
from datetime import datetime,time
from zoneinfo import ZoneInfo
from urllib.parse import quote
from urllib.request import Request, urlopen
from klar_abc_v2 import DAYS, simulate

from fastapi.responses import HTMLResponse, JSONResponse

CAP = 2500


MIN_MEDIAN_TURNOVER=5_000_000

def history_with_volume(item):
    zone=ZoneInfo("Europe/Stockholm")
    now=datetime.now(zone)
    u="https://query1.finance.yahoo.com/v8/finance/chart/"+quote(item["symbol"],safe="")
    req=Request(u+"?range=5y&interval=1d",headers={"User-Agent":"Mozilla/5.0"})
    with urlopen(req,timeout=12) as res_file:
        res=json.load(res_file).get("chart",{}).get("result") or []
    if not res or res[0].get("meta",{}).get("currency")!="SEK":
        raise ValueError("Ingen verifierad SEK-historik")
    obj=res[0]
    q=obj["indicators"]["quote"][0]
    bars=[]
    for i,ts in enumerate(obj.get("timestamp",[])):
        day=datetime.fromtimestamp(ts,zone).date()
        if day>now.date() or (day==now.date() and now.time()<time(18,15)): continue
        vals=[q[k][i] for k in ("open","high","low","close")]
        if not all(isinstance(v,(int,float)) and math.isfinite(v) and v>0 for v in vals): continue
        o,h,l,c=vals
        if h<max(o,c) or l>min(o,c): continue
        vol=q.get("volume",[])
        v=vol[i] if i<len(vol) else None
        bars.append(dict(date=str(day),open=o,high=h,low=l,close=c,volume=v))
    if not any(isinstance(b["volume"],(int,float)) and math.isfinite(b["volume"]) and b["volume"]>0 for b in bars):
        raise ValueError("Ingen verifierbar volymhistorik")
    return bars

def study(bars):
    """Confirmed daily close above prior 20 daily highs. Limit is valid next session only."""
    if len(bars) < 20+DAYS+2:
        raise ValueError("Otillräcklig historik (behöver minst 42 dagsljus)")
    if any(a["date"] >= b["date"] for a,b in zip(bars,bars[1:])):
        raise ValueError("Dagsljusen är inte strikt datumordnade")
    rows=[]
    for i in range(20,len(bars)-DAYS-1):
        a=bars[i]; e,s=a["close"],a["low"]
        if not (10<=e<=500 and 0<s<e):
            continue
        prior=bars[i-20:i]
        top=max(b["high"] for b in prior)
        if e<=top: continue
        if not all(isinstance(b.get("volume"),(int,float)) and math.isfinite(b["volume"]) and b["volume"]>=0 for b in prior): continue
        traded=median(b["close"]*b["volume"] for b in prior)
        if traded<MIN_MEDIAN_TURNOVER: continue
        j=i+1
        d=bars[j]
        row=dict(date=a["date"],order_date=d["date"],status="untouched",ambiguous=False,
                 signal_open=a["open"],signal_close=e,signal_low=s,prior_high_20=top,
                 median_turnover_20=traded,limit=e,stop=s,shares=math.floor(CAP/e),
                 open_day4=d["open"],high_day4=d["high"],low_day4=d["low"],close_day4=d["close"])
        rows.append(row)
        if d["open"]<=s:
            row["status"]="gap_skipped"
            continue
        if d["low"]>e:
            continue
        fill=min(e,d["open"])
        risk=fill-s
        tp=fill+2*risk
        ambiguous=d["open"]>e and d["high"]>=tp and d["close"]<tp
        row.update(status="filled", fill=fill, target=tp, planned_risk=risk,ambiguous=ambiguous)
        hit=simulate(bars,j,e,s,tp,inclusive=False)
        nohit=simulate(bars,j,e,s,tp,inclusive=False,skip_fill_day_tp=True) if ambiguous else hit
        row["strict"]=dict(hit=hit,nohit=nohit)
    return rows


def metrics(rows, fee):
    r=[]
    for x in rows:
        if x["status"]!="filled": continue
        f=x["fill"]; size=x["shares"]
        outcomes=sorted(size*(y["price"]-f-fee*(y["price"]+f)) for y in x["strict"].values())
        r.append((outcomes[0],outcomes[1],size*x["planned_risk"]))
    return dict(signals=len(rows),fills=len(r),gaps=sum(x["status"]=="gap_skipped" for x in rows),
                untouched=sum(x["status"]=="untouched" for x in rows),
                ambiguous=sum(x["ambiguous"] for x in rows),
                net_low=sum(a for a,_,_ in r) if r else None,net_high=sum(b for _,b,_ in r) if r else None,
                average_r_low=sum(a/c for a,_,c in r)/len(r) if r else None,
                average_r_high=sum(b/c for _,b,c in r)/len(r) if r else None,
                wins_low=sum(a>0 for a,_,_ in r),wins_high=sum(b>0 for _,b,_ in r))


def summary(rows,fee):
    years=sorted({x["date"][:4] for x in rows})
    return [dict(label="Totalt",**metrics(rows,fee)),dict(label="2025–2026",**metrics([x for x in rows if x["date"]>="2025-01-01"],fee))]+[
        dict(label=y,**metrics([x for x in rows if x["date"][:4]==y],fee)) for y in years]


def install(app, universe, history):
    path=Path(os.environ.get("UTBROTT20_STATE_PATH","/tmp/klar-utbrott20-v2.json"))
    lock=threading.Lock()
    empty=dict(status="idle", done=[], rows=[], errors=[], total=0, note="", error=None, symbols={})
    try:
        job=json.loads(path.read_text())
        if job["status"]=="running": job["status"]="paused"
    except (OSError,ValueError,KeyError):
        job=empty.copy()
    thread=None

    def save():
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, allow_nan=False))
        tmp.replace(path)

    def work():
        try:
            symbols=job["symbols"]
            if not symbols:
                items,note=universe("SE")
                symbols={i["symbol"]:i for i in items if i.get("exchange") in ("OMXSTO","FIRST_NORTH")}
                with lock:
                    job.update(total=len(symbols),note=note,symbols=symbols)
                    save()
            done=set(job["done"])
            for symbol,item in symbols.items():
                with lock:
                    if job["status"]!="running": return
                    if symbol in done: continue
                try:
                    rows=[dict(z,symbol=symbol,exchange=item["exchange"]) for z in study(history_with_volume(item))]
                    error=None
                except Exception as exc:
                    rows=[]; error=symbol+": "+str(exc)[:150]
                with lock:
                    job["rows"].extend(rows); job["done"].append(symbol)
                    if error: job["errors"].append(error)
                    if len(job["done"]) % 10 == 0: save()
            with lock:
                job["status"]="complete"; save()
        except Exception as exc:
            with lock:
                job.update(status="error",error=str(exc)[:180])
                try: save()
                except OSError: pass

    @app.get("/klar-utbrott20", response_class=HTMLResponse)
    def klar_utbrott20_page():
        return Path(__file__).with_name("klar-utbrott20.html").read_text(encoding="utf-8")

    @app.post("/api/klar-utbrott20/start")
    def klar_utbrott20_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-utbrott20/pause")
    def klar_utbrott20_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-utbrott20")
    def klar_utbrott20_stats(fee_pct:float=.30, max_price:int=250):
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Kostnad måste vara 0–5 % per sida."},status_code=422)
        with lock:
            rows=[x for x in job["rows"] if x["limit"]<=max_price]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, cap=CAP, min_median_turnover=MIN_MEDIAN_TURNOVER, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,fee_pct/100))

    @app.get("/api/klar-utbrott20/export")
    def klar_utbrott20_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version="utbrott20-1",fill_day_target_rule="After intraday limit fill, close at/above target settles target as reached; otherwise high at/above target is ambiguous.",position_cap=CAP,horizon=DAYS,gap_rule="Skip if next open <= signal low",
                                 stop_rules=["Close < signal low; exit at next open"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-utbrott20.json"})
