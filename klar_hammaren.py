"""Hammaren simulation; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from klar_abc_v2 import DAYS, simulate

from fastapi.responses import HTMLResponse, JSONResponse

CAP = 2500


def study(bars):
    """Three pre-hammer declines, hammer, breakout close, then purchase at open."""
    if len(bars) < DAYS+6:
        raise ValueError("Otillräcklig historik (behöver minst 26 dagsljus)")
    if any(a["date"] >= b["date"] for a,b in zip(bars,bars[1:])):
        raise ValueError("Dagsljusen är inte strikt datumordnade")
    rows=[]
    for j in range(5,len(bars)-DAYS):
        prev=bars[j-5:j-2]; a,c=bars[j-2:j]
        early=[x["close"] for x in prev]
        body=a["close"]-a["open"]
        if not (early[0]>early[1]>early[2] and body>0
                and a["open"]-a["low"]>=2*body
                and a["high"]-a["close"]<=body and c["close"]>a["high"]):
            continue
        d=bars[j]
        e,s=d["open"],a["low"]
        if not 10<=e<=500:
            continue
        row=dict(date=c["date"],hammer_date=a["date"],order_date=d["date"],
                 previous_closes=early,hammer_open=a["open"],hammer_close=a["close"],hammer_high=a["high"],hammer_low=s,
                 hammer_body=body,confirmation_close=c["close"], status="gap_skipped",ambiguous=False,
                 entry_open=e,stop=s,open_day4=e,high_day4=d["high"],low_day4=d["low"],close_day4=d["close"])
        rows.append(row)
        if e<=s: continue
        tp=e+2*(e-s)
        row.update(status="filled", fill=e, target=tp, planned_risk=e-s, shares=math.floor(CAP/e))
        hit=simulate(bars,j,e,s,tp,inclusive=False)
        row["strict"]=dict(hit=hit,nohit=hit)
    return rows


def metrics(rows, fee):
    r=[]
    for x in rows:
        if x["status"]!="filled": continue
        f=x["fill"]; size=x["shares"]
        outcomes=sorted(size*(y["price"]-f-fee*(y["price"]+f)) for y in x["strict"].values())
        r.append((outcomes[0],outcomes[1],size*x["planned_risk"]))
    return dict(signals=len(rows),fills=len(r),gaps=sum(x["status"]=="gap_skipped" for x in rows),
                untouched=0,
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
    path=Path(os.environ.get("HAMMAREN_STATE_PATH","/tmp/klar-hammaren.json"))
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
                    save()
            with lock:
                job["status"]="complete"; save()
        except Exception as exc:
            with lock:
                job.update(status="error",error=str(exc)[:180])
                try: save()
                except OSError: pass

    @app.get("/klar-hammaren", response_class=HTMLResponse)
    def klar_hammaren_page():
        return Path(__file__).with_name("klar-hammaren.html").read_text(encoding="utf-8")

    @app.post("/api/klar-hammaren/start")
    def klar_hammaren_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-hammaren/pause")
    def klar_hammaren_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-hammaren")
    def klar_hammaren_stats(fee_pct:float=.25, max_price:int=500):
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Courtage måste vara 0–5 % per sida."},status_code=422)
        if max_price not in (250,500):
            return JSONResponse({"error":"Välj pristak 250 eller 500 kr."},status_code=422)
        with lock:
            rows=[r for r in job["rows"] if r["entry_open"]<=max_price]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, cap=CAP, max_price=max_price, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,fee_pct/100))

    @app.get("/api/klar-hammaren/export")
    def klar_hammaren_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version="hammaren-1",fill_day_target_rule="Entry is at open; higher target reached on purchase day has known order.",position_cap=CAP,horizon=DAYS,gap_rule="Skip if first open after confirmation <= hammer low",
                                 stop_rules=["Close < hammer low; exit at next open"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-hammaren.json"})
