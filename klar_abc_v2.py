"""Isolated ABC V2. Calculations model fills; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from statistics import mean

from fastapi.responses import HTMLResponse, JSONResponse

HOLDOUT = "2025-01-01"
DAYS = 20


def simulate(bars, j, entry, stop, target, inclusive=False, skip_fill_day_tp=False):
    """Simulate one order branch. Stop confirmation cancels TP; exit at next open."""
    on_open = bars[j]["open"] <= entry
    for k in range(j, j+DAYS):
        b = bars[k]
        may_take_tp = k > j or on_open or not skip_fill_day_tp
        if may_take_tp and b["high"] >= target:
            return dict(reason="TP", date=b["date"],
                        price=max(target, b["open"]) if k > j else target)
        if b["close"] < stop or (inclusive and b["close"] == stop):
            b1 = bars[k+1]
            return dict(reason="SL nästa öppning", date=b1["date"], price=b1["open"])
    b = bars[j+DAYS-1]
    return dict(reason="Tidsgräns", date=b["date"], price=b["close"])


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
        if not (10 <= e <= 250 and s < e and b["open"] < s
                and (e+s)/2 < b["close"] <= e and c["close"] > e):
            continue
        abc = ("A" if c["open"] < e else "B" if c["low"] <= e else "C") if c["close"] > a["high"] else "Grund enbart"
        m20 = mean(x["close"] for x in bars[j-20:j])
        m50 = mean(x["close"] for x in bars[j-50:j])
        d = bars[j]
        tp = e+2*(e-s)
        row = dict(date=c["date"], order_date=d["date"], period="holdout" if c["date"] >= HOLDOUT else ("boundary" if bars[j+DAYS]["date"] >= HOLDOUT else "dev"),
                   group=abc, sma_filter=c["close"] < m20 and c["close"] > m50,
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
    a=[r for r in rows if r["group"]=="A"]
    return [
        ("Hela grundsignalen (inkl. A)", rows),
        ("A", a),
        ("Ej A (B + C + grund enbart)", [r for r in rows if r["group"]!="A"]),
        ("A + under SMA20 / över SMA50", [r for r in a if r["sma_filter"]]),
    ]


def _stats(rows, mode, fee):
    scores=[]
    def net(row, price):
        return (price-row["fill"]-fee*(price+row["fill"]))/row["planned_risk"]
    for row in rows:
        if row["status"]=="filled":
            exits=row[mode]
            lo,hi=sorted(net(row,x["price"]) for x in (exits["hit"],exits["nohit"]))
            scores.append((lo,hi))
    return dict(signals=len(rows), filled=len(scores), gaps=sum(r["status"]=="gap_skipped" for r in rows),
                untouched=sum(r["status"]=="untouched" for r in rows),
                ambiguous=sum(r["ambiguous"] for r in rows),
                low=mean(x[0] for x in scores) if scores else None, high=mean(x[1] for x in scores) if scores else None,
                net_win_low=sum(x[0]>0 for x in scores), net_win_high=sum(x[1]>0 for x in scores))


def summary(rows, mode, fee):
    out={}
    for period in ("all","dev","holdout"):
        subset=rows if period=="all" else [r for r in rows if r["period"]==period]
        out[period]=[dict(label=k,**_stats(v,mode,fee)) for k,v in sample_groups(subset)]
    return out


def install(app, universe, history):
    path=Path(os.environ.get("ABC_V2_STATE_PATH","/tmp/klar-abc-v2.json"))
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

    @app.get("/klar-abc-v2", response_class=HTMLResponse)
    def abc_v2_page():
        return Path(__file__).with_name("klar-abc-v2.html").read_text(encoding="utf-8")

    @app.post("/api/klar-abc-v2/start")
    def abc_v2_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-abc-v2/pause")
    def abc_v2_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-abc-v2")
    def abc_v2_stats(fee_pct:float=.25, inclusive:bool=False):
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Courtage måste vara 0–5 % per sida."},status_code=422)
        mode="inclusive" if inclusive else "strict"
        with lock:
            rows=job["rows"][:]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, holdout=HOLDOUT, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,mode,fee_pct/100))

    @app.get("/api/klar-abc-v2/export")
    def abc_v2_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version=2,holdout=HOLDOUT,horizon=DAYS,gap_rule="Skip if day 4 open <= stop",
                                 stop_rules=["Close < stop","Close <= stop"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-abc-v2.json"})
