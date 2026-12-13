"""EMA20 reclaim 2R simulation; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from klar_abc_v2 import DAYS, simulate

from fastapi.responses import HTMLResponse, JSONResponse

CAP = 2500


def study(bars):
    """Green daily EMA reclaim; the next trading session alone can fill."""
    if len(bars) < 60+DAYS+1:
        raise ValueError("Otillräcklig historik (behöver minst 81 dagsljus)")
    if any(a["date"] >= b["date"] for a,b in zip(bars,bars[1:])):
        raise ValueError("Dagsljusen är inte strikt datumordnade")
    ema = sum(x["close"] for x in bars[:20]) / 20
    rows = []
    for i in range(20, len(bars)-DAYS-1):
        a = bars[i]
        ema += (2/21)*(a["close"]-ema)
        if i < 59:
            continue
        e,s = a["close"],a["low"]
        if not (10<=e<=500 and 0<s<e and a["open"]<ema<e):
            continue
        j=i+1
        d=bars[j]
        row=dict(date=a["date"],order_date=d["date"],status="untouched",ambiguous=False,
                 signal_open=a["open"],signal_close=e,signal_low=s,ema20=ema,
                 limit=e,stop=s,shares=math.floor(CAP/e),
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
    return [dict(label="Totalt",**metrics(rows,fee))]+[
        dict(label=y,**metrics([x for x in rows if x["date"][:4]==y],fee)) for y in years]


def install(app, universe, history):
    path=Path(os.environ.get("EMA20_STATE_PATH","/tmp/klar-ema20-v2.json"))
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
                    rows=[dict(z,symbol=symbol,exchange=item["exchange"]) for z in study(history(item,"SE","5y"))]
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

    @app.get("/klar-ema20", response_class=HTMLResponse)
    def klar_ema20_page():
        return Path(__file__).with_name("klar-ema20.html").read_text(encoding="utf-8")

    @app.post("/api/klar-ema20/start")
    def klar_ema20_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-ema20/pause")
    def klar_ema20_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-ema20")
    def klar_ema20_stats(fee_pct:float=.25, max_price:int=250):
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Courtage måste vara 0–5 % per sida."},status_code=422)
        with lock:
            rows=[x for x in job["rows"] if x["limit"]<=max_price]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, cap=CAP, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,fee_pct/100))

    @app.get("/api/klar-ema20/export")
    def klar_ema20_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version="ema20-1",fill_day_target_rule="After intraday limit fill, close at/above target settles target as reached; otherwise high at/above target is ambiguous.",position_cap=CAP,horizon=DAYS,gap_rule="Skip if next open <= signal low",
                                 stop_rules=["Close < signal low; exit at next open"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-ema20.json"})
