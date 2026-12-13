"""Isolated ABC V3. Calculations model fills; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from statistics import mean
from klar_abc_v2 import DAYS, HOLDOUT, simulate, _stats

from fastapi.responses import HTMLResponse, JSONResponse

def study(bars):
    """Classify on completed L3; 50 prior closes inclusive and 21 following bars."""
    if len(bars) < 71:
        raise ValueError("Otillräcklig historik (behöver minst 71 dagsljus)")
    if any(a["date"] >= b["date"] for a,b in zip(bars,bars[1:])):
        raise ValueError("Dagsljusen är inte strikt datumordnade")
    rows = []
    for j in range(50, len(bars)-DAYS):
        a,b,c = bars[j-3:j]
        e,s = a["open"],a["close"]
        if not (7 <= e <= 1000 and s < e and b["open"] < s
                and s < b["close"] <= e and c["close"] > max(e, c["open"])):
            continue
        abc = ("A" if c["open"] < e else "B" if c["low"] <= e else "C") if c["close"] > a["high"] else "Grund enbart"
        l2_mid_pass=b["close"]>(e+s)/2
        l3_open_below=c["open"]<e
        l3_above_high=c["close"]>a["high"]
        m20 = mean(x["close"] for x in bars[j-20:j])
        m50 = mean(x["close"] for x in bars[j-50:j])
        d = bars[j]
        tp = e+2*(e-s)
        row = dict(date=c["date"], order_date=d["date"], period="holdout" if c["date"] >= HOLDOUT else ("boundary" if bars[j+DAYS]["date"] >= HOLDOUT else "dev"),
                   group=abc, l2_mid_pass=l2_mid_pass, l2_open=b["open"],l2_close=b["close"],l2_midpoint=(e+s)/2,
                   l3_open_below=l3_open_below,l3_above_high=l3_above_high,l3_open=c["open"],l1_high=a["high"], sma_filter=c["close"] < m20 and c["close"] > m50,
                   sma20=m20, sma50=m50, l3_close=c["close"],
                   l3_color="Grön" if c["close"]>c["open"] else "Röd" if c["close"]<c["open"] else "Doji",
                   limit=e, stop=s, target=tp, planned_risk=e-s, open_day4=d["open"],
                   status="untouched", ambiguous=False)
        rows.append(row)
        if d["open"] <= s:
            row["status"] = "gap_skipped"
            continue
        if d["low"] > e:
            continue
        fill=min(e,d["open"])
        row.update(status="filled", fill=fill, actual_distance_to_stop=fill-s,
                   ambiguous=d["open"]>e and d["high"]>=tp)
        for tag,inclusive in (("strict",False),("inclusive",True)):
            hit=simulate(bars,j,e,s,tp,inclusive)
            nohit=simulate(bars,j,e,s,tp,inclusive,True) if row["ambiguous"] else hit
            row[tag]=dict(hit=hit,nohit=nohit)
    return rows


def sample_groups(rows):
    strict = [r for r in rows if r["l2_mid_pass"]]
    weak = [r for r in rows if not r["l2_mid_pass"]]
    opens = [r for r in rows if r["l3_open_below"]]
    a_high = [r for r in opens if r["l3_above_high"]]
    groups = [
        ("matris", "L2 över mitt · L3 över högsta", [r for r in a_high if r["l2_mid_pass"]]),
        ("matris", "L2 över mitt · L3 över öppning, högst vid högsta", [r for r in opens if r["l2_mid_pass"] and not r["l3_above_high"]]),
        ("matris", "L2 högst vid mitt · L3 över högsta", [r for r in a_high if not r["l2_mid_pass"]]),
        ("matris", "L2 högst vid mitt · L3 över öppning, högst vid högsta", [r for r in opens if not r["l2_mid_pass"] and not r["l3_above_high"]]),
        ("matris", "Båda L2-grupperna · L3 över högsta", a_high),
        ("matris", "Båda L2-grupperna · L3 över öppning, högst vid högsta", [r for r in opens if not r["l3_above_high"]]),
        ("l2", "Alla · L2 över L1-stängning", rows),
        ("l2", "L2 över mitten", strict),
        ("l2", "L2 över L1-stängning, högst vid mitten", weak),
        ("l2", "L3 öppnar under L1-öppning · båda L2-grupper", opens),
    ]
    for group in ("A","B","C","Grund enbart"):
        for bucket, suffix in ((strict,"över mitten"),(weak,"högst vid mitten")):
            groups.append(("abc",group+" · L2 "+suffix,[r for r in bucket if r["group"]==group]))
    return groups


def summary(rows, mode, fee, sma_only=False):
    if sma_only: rows=[r for r in rows if r["sma_filter"]]
    out={}
    for period in ("all","dev","holdout"):
        subset=rows if period=="all" else [r for r in rows if r["period"]==period]
        out[period]=[dict(section=sec,label=k,**_stats(v,mode,fee)) for sec,k,v in sample_groups(subset)]
    return out


def install(app, universe, history):
    path=Path(os.environ.get("ABC_V3_GREEN_7_1000_STATE_PATH","/tmp/klar-abc-v3-green-7-1000.json"))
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

    @app.get("/klar-abc-v3", response_class=HTMLResponse)
    def abc_v3_page():
        return Path(__file__).with_name("klar-abc-v3.html").read_text(encoding="utf-8")

    @app.post("/api/klar-abc-v3/start")
    def abc_v3_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-abc-v3/pause")
    def abc_v3_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-abc-v3")
    def abc_v3_stats(fee_pct:float=.25, inclusive:bool=False, sma_only:bool=False, max_price:int=1000):
        if max_price not in (250,1000):
            return JSONResponse({"error":"Välj högst 250 eller 1 000 kr."},status_code=422)
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Courtage måste vara 0–5 % per sida."},status_code=422)
        mode="inclusive" if inclusive else "strict"
        with lock:
            rows=[x for x in job["rows"] if (10 if max_price==250 else 7)<=x["limit"]<=max_price]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, max_price=max_price, min_price=10 if max_price==250 else 7, holdout=HOLDOUT, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,mode,fee_pct/100,sma_only))

    @app.get("/api/klar-abc-v3/export")
    def abc_v3_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version="3-green-7-1000-1",min_price=7,max_price=1000,l3_rule="Close > both L3 open and L1 open",holdout=HOLDOUT,horizon=DAYS,gap_rule="Skip if day 4 open <= stop",
                                 stop_rules=["Close < stop","Close <= stop"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-abc-v3-green-1000.json"})
