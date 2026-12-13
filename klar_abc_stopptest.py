"""ABC stop comparison; never place orders."""
import json
import math
import os
import threading
from pathlib import Path
from klar_abc_v3 import study as signal_study
from klar_abc_v2 import DAYS, HOLDOUT, simulate, _stats

from fastapi.responses import HTMLResponse, JSONResponse

def study(bars):
    """Reuse the exact V3 signal cohort; model both stops on the same history."""
    dates={b["date"]:i for i,b in enumerate(bars)}
    rows=[]
    for base in signal_study(bars):
        j=dates[base["order_date"]]
        limit=base["limit"]
        stop=bars[j-2]["low"]
        target=limit+2*(limit-stop)
        core={k:v for k,v in base.items() if k not in ("stop","target","planned_risk","status","ambiguous","fill","actual_distance_to_stop","strict","inclusive")}
        variant=dict(core,stop=stop,target=target,planned_risk=limit-stop,status="untouched",ambiguous=False)
        rows.append(dict(core,red=base,green=variant))
        d=bars[j]
        if d["open"] <= stop:
            variant["status"]="gap_skipped"
            continue
        if d["low"] > limit:
            continue
        fill=min(limit,d["open"])
        variant.update(status="filled",fill=fill, actual_distance_to_stop=fill-stop,
                       ambiguous=d["open"]>limit and d["high"]>=target)
        for tag,inclusive in (("strict",False),("inclusive",True)):
            hit=simulate(bars,j,limit,stop,target,inclusive)
            nohit=simulate(bars,j,limit,stop,target,inclusive,True) if variant["ambiguous"] else hit
            variant[tag]=dict(hit=hit,nohit=nohit)
    return rows


def summary(rows, mode, fee, sma_only=False):
    if sma_only: rows=[r for r in rows if r["sma_filter"]]
    out={}
    for period in ("all","dev","holdout"):
        subset=rows if period=="all" else [r for r in rows if r["period"]==period]
        a=[r for r in subset if r["group"]=="A"]
        groups=(
            ("Alla V3-signaler",subset),
            ("A · båda L2-grupperna",a),
            ("A · L2 över mitten",[r for r in a if r["l2_mid_pass"]]),
            ("A · L2 högst vid mitten",[r for r in a if not r["l2_mid_pass"]]),
            ("A + under SMA20 / över SMA50",[r for r in a if r["sma_filter"]]),
        )
        out[period]=[]
        for label,group in groups:
            paired=[r for r in group if r["red"]["status"]==r["green"]["status"]=="filled"]
            sums={}
            for side in ("red","green"):
                sums[side]=_stats([r[side] for r in group],mode,fee)
                sums[side+"_paired"]=_stats([r[side] for r in paired],mode,fee)
            out[period].append(dict(label=label,paired=len(paired),**sums))
    return out


def install(app, universe, history):
    path=Path(os.environ.get("ABC_STOP_STATE_PATH","/tmp/klar-abc-stopptest.json"))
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

    @app.get("/klar-abc-stopptest", response_class=HTMLResponse)
    def abc_stop_page():
        return Path(__file__).with_name("klar-abc-stopptest.html").read_text(encoding="utf-8")

    @app.post("/api/klar-abc-stopptest/start")
    def abc_stop_start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive() or job["status"]=="complete":
                return {"status":job["status"]}
            job.update(status="running",error=None); save()
            thread=threading.Thread(target=work,daemon=True); thread.start()
            return {"status":"running"}

    @app.post("/api/klar-abc-stopptest/pause")
    def abc_stop_pause():
        with lock:
            if job["status"]=="running": job["status"]="paused"; save()
            return {"status":job["status"]}

    @app.get("/api/klar-abc-stopptest")
    def abc_stop_stats(fee_pct:float=.25, inclusive:bool=False, sma_only:bool=False):
        if not math.isfinite(fee_pct) or not 0 <= fee_pct <= 5:
            return JSONResponse({"error":"Courtage måste vara 0–5 % per sida."},status_code=422)
        mode="inclusive" if inclusive else "strict"
        with lock:
            rows=job["rows"][:]
            info={k:job[k] for k in ("status","total","note","error")}
            info.update(done=len(job["done"]),errors=len(job["errors"]))
        return dict(**info, holdout=HOLDOUT, first=min((x["date"] for x in rows),default=None),
                    last=max((x["date"] for x in rows),default=None), groups=summary(rows,mode,fee_pct/100,sma_only))

    @app.get("/api/klar-abc-stopptest/export")
    def abc_stop_export():
        with lock:
            job_out={k:job[k] for k in ("status","done","total","note","rows","errors","error")}
            data=json.dumps(dict(version="stopptest-1",holdout=HOLDOUT,horizon=DAYS,gap_rule="Skip each variant if day 4 open <= its stop",
                                 stop_rules=["Close < stop","Close <= stop"],**job_out),ensure_ascii=False,allow_nan=False)
        return JSONResponse(json.loads(data),headers={"Content-Disposition":"attachment; filename=klar-abc-stopptest.json"})
