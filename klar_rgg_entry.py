"""KLAR RGG Entry Lab: isolated historical replay (no live orders)."""
import json, math, threading, time, hashlib
import klar_indicator_lab as indicator
from pathlib import Path
from statistics import mean
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse

ROOT=Path(__file__).parent
CAPITAL, POSITION, SLOTS=22000,3000,6
FEE, SLIP=.0025,.0015
FIRST, LAST, SPLIT="2022-01-03","2026-12-16","2026-01-01"
WAIT,HOLD=5,20
DAY_RRS=(1,1.5,1.6,1.7,1.8,1.9,2)
ENTRIES=("L1 Open","L2 High","L1 mitt","L2 Close")
STOPS=("L2 Low","L1 Close")
VARIANTS=[(e,s) for e in ENTRIES for s in STOPS]

def fee(v): return max(1,v*FEE)
def valid(b):
    o,h,l,c=(b[k] for k in ("open","high","low","close"))
    return all(math.isfinite(x) and x>0 for x in (o,h,l,c)) and l<=min(o,c)<=max(o,c)<=h

def signal_rows(bars,symbol):
    bars=[b for b in bars if b["date"]<=LAST]
    if any(a["date"]>=b["date"] for a,b in zip(bars,bars[1:])):raise ValueError("Datum ej stigande")
    if not all(valid(b) for b in bars):raise ValueError("Ogiltiga OHLC")
    rows=[]; censored=0
    v=lambda b:[b[k] for k in ("open","high","low","close")]
    for i in range(2,len(bars)):
        a,b,c=bars[i-2:i+1]
        if not FIRST<=c["date"]<=LAST:continue
        o1,h1,l1,c1=v(a);o2,h2,l2,c2=v(b);o3,h3,l3,c3=v(c)
        if not (10<=c3<=250 and c1<o1 and o2<c1<c2<=o1 and o3<c3 and c3>o1):continue
        # Identical complete follow-up horizon for all variants; never used for entry selection.
        fs=bars[i+1:i+1+WAIT+HOLD]
        if len(fs)<WAIT+HOLD:censored+=1;continue
        rows.append([c["date"],symbol,[o1,h2,(o1+c1)/2,c2],[l2,c1],[[x["date"],*v(x)] for x in fs]])
    return rows,censored

def signal_rows_rg(bars,symbol):
    """Two-candle signal known at L2 close. No future L3 confirmation filter."""
    bars=[b for b in bars if b["date"]<=LAST]
    if any(a["date"]>=b["date"] for a,b in zip(bars,bars[1:])):raise ValueError("Datum ej stigande")
    if not all(valid(b) for b in bars):raise ValueError("Ogiltiga OHLC")
    rows=[]; censored=0
    v=lambda b:[b[k] for k in ("open","high","low","close")]
    for i in range(1,len(bars)):
        a,b=bars[i-1:i+1]
        if not FIRST<=b["date"]<=LAST:continue
        o1,h1,l1,c1=v(a);o2,h2,l2,c2=v(b)
        if not (10<=c2<=250 and c1<o1 and o2<c1<c2<=o1):continue
        # Same administrative follow-up window as A; no filtering on L3 colour or close.
        fs=bars[i+1:i+1+WAIT+HOLD]
        if len(fs)<WAIT+HOLD:censored+=1;continue
        rows.append([b["date"],symbol,[o1,h2,(o1+c1)/2,c2],[l2,c1],[[x["date"],*v(x)] for x in fs]])
    return rows,censored

def simulate(row,ei,si,slip=SLIP,rr=2,wait=WAIT):
    date,symbol,entries,stops,fs=row
    limit,stop=entries[ei],stops[si]
    if not (10<=limit<=250 and 0<stop<limit):return None
    qty=int(POSITION/limit)
    if not qty:return None
    reserved=qty*limit+fee(qty*limit)
    target=limit+rr*(limit-stop)
    order=dict(symbol=symbol,signal=date,limit=limit,stop=stop,target=target,qty=qty,reserved=reserved,filled=False,end=fs[wait-1][0])
    # Opening price improvement; a mere intraday touch is not sufficient to assume fill.
    j=next((k for k,x in enumerate(fs[:wait]) if x[1]<=limit or x[3]<limit),None)
    if j is None:return order
    fill=min(limit,fs[j][1])
    reason="Tid"; gap=False; end=None
    for k in range(j,j+HOLD):
        day,op,hi,lo,cl=fs[k]
        # TP is placed after the fill session, so ambiguous same-day sequences never earn TP.
        if k>j and (op>=target or hi>target):
            end=k;price=max(target,op);reason="TP";break
        if cl<=stop:
            end=k+1; opening=fs[end][1];price=opening*(1-slip)
            gap=opening<stop;reason="Gap SL" if gap else "SL stängning";break
        if k==j+HOLD-1:
            end=k+1;price=fs[end][1]*(1-slip)
    paid=qty*fill; got=qty*price
    pnl=got-paid-fee(paid)-fee(got)
    return dict(order,filled=True,end=fs[end][0],entry_date=fs[j][0],entry=fill,exit=price,pnl=pnl,reason=reason,gap=gap,entry_gap=fill<=stop,days=end-j+1)

def portfolio(rows,ei,si,slip=SLIP,rr=2,wait=WAIT):
    cash=CAPITAL; pending=[]; closed=[]; placed=expired=blocked=invalid=0
    def settle(through):
        nonlocal pending,cash,expired
        due=sorted((t for t in pending if t["end"]<=through),key=lambda t:(t["end"],t["symbol"]))
        pending=[t for t in pending if t["end"]>through]
        for t in due:
            cash+=t["reserved"]+t.get("pnl",0)
            if t["filled"]:closed.append(t)
            else:expired+=1
    for row in rows:
        day,sym,entries,stops,_=row
        settle(day)
        limit,stop=entries[ei],stops[si]
        if not (10<=limit<=250 and 0<stop<limit):invalid+=1;continue
        qty=int(POSITION/limit);reserved=qty*limit+fee(qty*limit)
        # Decide before looking at OHLC after signal close. Reserve a slot and all cash.
        if len(pending)>=SLOTS or cash<reserved or any(t["symbol"]==sym for t in pending):
            blocked+=1;continue
        t=simulate(row,ei,si,slip,rr,wait)
        pending.append(t);cash-=reserved;placed+=1
    settle("9999-12-31")
    p=[t["pnl"] for t in closed];w=[x for x in p if x>0];l=[x for x in p if x<0]
    net=sum(p)
    assert placed==len(p)+expired and len(rows)==placed+blocked+invalid
    assert abs(cash-CAPITAL-net)<1e-5
    return dict(signals=len(rows),placed=placed,filled=len(p),missed=expired,blocked=blocked,invalid=invalid,
                wins=len(w),losses=len(l),flat=len(p)-len(w)-len(l),winrate=round(100*len(w)/len(p),2) if p else None,
                avgwin=round(mean(w),2) if w else None,avgloss=round(mean(l),2) if l else None,
                pf=round(sum(w)/-sum(l),3) if l else None,net=round(net,2),gap_sl=sum(t["gap"] for t in closed),
                gap_entry=sum(t["entry_gap"] for t in closed),worst=round(min(p),2) if p else None,trades=closed)

def selftest():
    fs=[[f"2026-02-{k+1:02d}",110,111,109,110] for k in range(WAIT+HOLD)]
    row=["2026-01-30","TEST",[100,98,97,96],[95,94],fs]
    assert not simulate(row,0,0)["filled"]
    fs[0][1:]=[101,104,100,102]
    assert not simulate(row,0,0)["filled"] # strict limit penetration
    fs[0][1:]=[99,110,98,99]
    fs[1][1:]=[99,100,90,94]
    fs[2][1:]=[90,95,89,92]
    t=simulate(row,0,0)
    assert t["entry"]==99 and t["target"]==110 and t["reason"]=="Gap SL" and t["exit"]<90
    fs[1][1:]=[111,112,110,111]
    t=simulate(row,0,0)
    assert t["reason"]=="TP" and t["exit"]==111
    p=portfolio([row],0,0)
    assert p["filled"]==1 and p["wins"]==1 and p["net"]==round(t["pnl"],2)
    same_day=[["2026-01-30",str(i),row[2],row[3],fs] for i in range(7)]
    p=portfolio(same_day,0,0)
    assert p["filled"]==6 and p["blocked"]==1
    # A red followed by a gapped green within its body, confirmed by green over L1 open.
    bars=[dict(date="2026-01-27",open=100,high=101,low=94,close=95),dict(date="2026-01-28",open=94,high=99,low=93,close=98),dict(date="2026-01-29",open=98,high=103,low=97,close=102)]
    bars += [dict(zip(("date","open","high","low","close"),x)) for x in fs]
    rows,_=signal_rows(bars,"TEST")
    assert rows[0][2]==[100,99,97.5,98] and rows[0][3]==[93,95]
    fs[1][1:]=[100,106,99,104]
    t1=simulate(row,0,0,rr=1)
    t2=simulate(row,0,0,rr=2)
    assert t1["target"]==105 and t1["exit"]==105 and t1["end"]==fs[1][0]
    assert t2["target"]==110 and t2["end"]>t1["end"]
    assert portfolio([row],0,0,rr=1)["net"]==round(t1["pnl"],2)
    fs[0][1:]=[105,108,101,107]
    fs[1][1:]=[99,104,98,102]
    d=simulate(row,0,0,rr=1.5,wait=1)
    assert not d["filled"] and d["end"]==fs[0][0]
    assert simulate(row,0,0,rr=1.5,wait=5)["filled"]
    q=portfolio([row],0,0,rr=1.5,wait=1)
    assert q["filled"]==0 and q["missed"]==1 and q["net"]==0
    fs[0][1:]=[99,110,98,99]
    for rr in DAY_RRS:
        t=simulate(row,0,0,rr=rr,wait=1)
        assert t["filled"] and t["entry_date"]==fs[0][0] and abs(t["target"]-(100+rr*5))<1e-8
    br,_=signal_rows_rg(bars,"TEST")
    assert br[0][0]=="2026-01-28" and br[0][4][0][0]=="2026-01-29"
    assert br[0][2][2]==97.5 and br[0][3][0]==93
    # Change L3 to red without changing L1/L2: B remains accepted, A rejected.
    changed=[dict(x) for x in bars]
    changed[2].update(open=99,high=103,low=96,close=97)
    br2,_=signal_rows_rg(changed,"TEST")
    ar2,_=signal_rows(changed,"TEST")
    assert br2[0][:4]==br[0][:4] and not any(x[0]=="2026-01-29" for x in ar2)
    return "A/B chronology, B without L3 confirmation, next-day expiry and all previous checks passed"

def install(app,history):
    root=Path("/tmp/klar-rgg-entry-v1");root.mkdir(exist_ok=True)
    state=root/"result-indicator-v1.json"
    symbols=sorted(set(json.loads((ROOT/"klar-color-universe.json").read_text())))
    lock=threading.RLock();thread=None
    try:job=json.loads(state.read_text())
    except (OSError,ValueError):job=dict(status="idle",done=0,total=len(symbols),usable=0,errors=[],signals=0,censored=0)
    def save():
        tmp=root/"result.tmp";tmp.write_text(json.dumps(job,ensure_ascii=False,allow_nan=False));tmp.replace(state)
    def summary(m):return {k:v for k,v in m.items() if k!="trades"}
    def worker():
        allrows=[]; rgrows=[]; rgcensored=0; feature_map={}; registry=set()
        try:
            print("RGG_AB_SELFTEST "+selftest(),flush=True)
            print("INDICATOR_SELFTEST "+indicator.selftest(),flush=True)
            index={}; index_meta={"symbol":"^OMX","status":"unavailable"}
            try:
                loader=getattr(history.__globals__.get("_history_cached"),"__wrapped__",None)
                idx=loader("^OMX","SE","5y",None) if loader else history({"symbol":"^OMX"},"SE","5y")
                index={b["date"]:b["close"] for b in idx if b["date"]<=LAST}
                index_meta.update(status="ok",bars=len(index))
            except Exception as exc:index_meta["error"]=str(exc)[:150]
            print("INDICATOR_INDEX "+json.dumps(index_meta),flush=True)
            def fetch(sym):
                path=root/(sym+".json")
                if path.exists():
                    cached=json.loads(path.read_text())
                    if "features" in cached:return cached
                # Bypass app's large shared LRU to keep memory low on the free instance.
                loader=getattr(history.__globals__.get("_history_cached"),"__wrapped__",None)
                bars=loader(sym,"SE","5y",None) if loader else history({"symbol":sym},"SE","5y")
                rows,censored=signal_rows(bars,sym)
                rg_rows,rg_censored=signal_rows_rg(bars,sym)
                features=indicator.features(bars,rows,index)
                coverage=dict(features=features,symbol=sym,rows=rows,censored=censored,rg_rows=rg_rows,rg_censored=rg_censored,bars=len(bars),first=bars[0]["date"],last=bars[-1]["date"])
                path.write_text(json.dumps(coverage,allow_nan=False))
                return coverage
            for i in range(0,len(symbols),6):
                with ThreadPoolExecutor(max_workers=6) as pool:
                    futures={pool.submit(fetch,s):s for s in symbols[i:i+6]}
                    for f in as_completed(futures):
                        sym=futures[f]
                        try:
                            result=f.result();allrows.extend(result["rows"]);rgrows.extend(result["rg_rows"]);rgcensored+=result["rg_censored"]
                            for day,names in result["features"].items():
                                if day=="_registry":registry.update(names)
                                else:feature_map[(day,sym)]=names
                            with lock:
                                job["usable"]+=1;job["signals"]+=len(result["rows"]);job["censored"]+=result["censored"]
                        except Exception as e:
                            with lock:job["errors"].append(sym+": "+str(e)[:150])
                        with lock:job["done"]+=1
                if i%60==0:print("RGG_AB_PROGRESS "+str(job["done"])+"/"+str(len(symbols))+" usable="+str(job["usable"]),flush=True)
            if not allrows:raise ValueError("Inga verifierade RGG-signaler i hämtad historik")
            allrows.sort(key=lambda r:(r[0],r[1]))
            parts={"all":allrows,"dev":[r for r in allrows if r[0]<SPLIT and r[4][-1][0]<SPLIT],"check":[r for r in allrows if r[0]>=SPLIT]}
            if not parts["dev"] or not parts["check"]:raise ValueError("Båda delperioder måste ha data")
            out=[]
            fingerprint=hashlib.sha256(json.dumps(allrows,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            old=json.loads((ROOT/"klar-rgg-entry-rr-summary-2026-12-17.json").read_text())
            old_rows={(x["entry"],x["stop"],x["rr"]):x for x in old["results"]}
            same_data=fingerprint==old["coverage"]["fingerprint"]
            rgrows.sort(key=lambda r:(r[0],r[1]))
            rgparts={"all":rgrows,"dev":[r for r in rgrows if r[0]<SPLIT and r[4][-1][0]<SPLIT],"check":[r for r in rgrows if r[0]>=SPLIT]}
            if not all(rgparts.values()):raise ValueError("Otillräckliga RG-signaler")
            ab=[]
            for name,cohort in (("A",parts),("B",rgparts)):
                item=dict(variant=name,entry="L1 mitt",stop="L2 Low",rr=2,wait=1,signal="RGG" if name=="A" else "RG")
                full={**item}
                for key,rows in cohort.items():
                    detail=portfolio(rows,ENTRIES.index("L1 mitt"),STOPS.index("L2 Low"),rr=2,wait=1)
                    full[key]=detail
                    item[key]=summary(detail)
                fname=f"trades-ab-{name}.json"
                (root/fname).write_text(json.dumps(full,ensure_ascii=False,allow_nan=False))
                item["trade_file"]=fname
                ab.append(item)
                print("RGG_AB_RESULT "+json.dumps({k:item[k] for k in ("variant","signal","all","check")},ensure_ascii=False),flush=True)
            previous=json.loads((ROOT/"klar-rgg-entry-nextday-summary-2026-12-17.json").read_text())
            reference=next(x for x in previous["results"] if x["wait"]==1 and x["rr"]==2 and x["entry"]=="L1 mitt" and x["stop"]=="L2 Low")
            ab_match=all(ab[0][k]==reference[k] for k in ("all","check"))
            ab_meta=dict(variants=ab,same_data=same_data,baseline_match=ab_match,rg_censored=rgcensored,rg_signals=len(rgrows),rgg_signals=len(allrows),fingerprint=fingerprint,first=FIRST,cutoff=LAST)
            with lock:job["ab"]=ab_meta
            print("RGG_AB_COMPLETE "+json.dumps({**{k:job[k] for k in ("done","total","usable","signals","censored")},"rg_censored":rgcensored,"rg_signals":len(rgrows),"baseline_match":ab_match,"same_data":same_data,"fingerprint":fingerprint}),flush=True)
            try:
                study=indicator.research(allrows,feature_map,registry,portfolio,index_meta,fingerprint,ab_match)
                with lock:job["indicator"]=study;save()
            except Exception as ex:
                with lock:job["indicator_error"]=str(ex)[:300]
                print("INDICATOR_ERROR "+str(ex),flush=True)
            for wait,rrs in ((1,DAY_RRS),(5,(1,2))):
                for rr in rrs:
                    for ei,e in enumerate(ENTRIES):
                        for si,s in enumerate(STOPS):
                            item=dict(entry=e,stop=s,rr=rr,wait=wait)
                            full={**item}
                            for key,rows in parts.items():
                                detail=portfolio(rows,ei,si,rr=rr,wait=wait)
                                full[key]=detail
                                item[key]=summary(detail)
                            # Each full trade list is persisted individually, avoiding a large in-memory result.
                            fname=f"trades-{wait}-{rr}-{ei}-{si}.json"
                            (root/fname).write_text(json.dumps(full,ensure_ascii=False,allow_nan=False))
                            item["trade_file"]=fname
                            out.append(item)
                            print("RGG_DAY_RESULT "+json.dumps({k:item[k] for k in ("entry","stop","rr","wait","all","check")},ensure_ascii=False),flush=True)
            matched=sum(all(x[k]==old_rows[(x["entry"],x["stop"],x["rr"])][k] for k in ("all","check")) for x in out if x["wait"]==5)
            result=dict(variants=out,baseline_matches=matched,same_data=same_data,data_fingerprint=fingerprint,first=allrows[0][0],last=allrows[-1][0],cutoff=LAST,split=SPLIT,capital=CAPITAL,position=POSITION,slots=SLOTS,fee=FEE,slip=SLIP,wait=WAIT,hold=HOLD)
            with lock:job.update(status="complete",result=result);save()
            print("RGG_DAY_COMPLETE "+json.dumps({**{k:job[k] for k in ("done","total","usable","signals","censored")},"baseline_matches":matched,"same_data":same_data,"fingerprint":fingerprint}),flush=True)
        except Exception as e:
            with lock:job.update(status="error",error=str(e)[:400]);save()
            print("RGG_AB_ERROR "+str(e),flush=True)
    def start():
        nonlocal thread
        with lock:
            if thread and thread.is_alive():return {"status":"running"}
            if job["status"]=="complete":return {"status":"complete"}
            job.clear();job.update(status="running",done=0,total=len(symbols),usable=0,errors=[],signals=0,censored=0)
            thread=threading.Thread(target=worker,daemon=True);thread.start()
            return {"status":"running"}
    @app.on_event("startup")
    def auto_run():
        if job["status"]!="complete":start()
    @app.get("/klar-rgg-entry",response_class=HTMLResponse)
    def page():return (ROOT/"klar-rgg-entry.html").read_text(encoding="utf-8")
    @app.get("/api/klar-rgg-entry")
    def status():
        with lock:
            info={k:v for k,v in job.items() if k not in ("result","errors","indicator")}
            info.update(errors=len(job["errors"]),error_examples=job["errors"][:15])
            if job.get("result"):
                r=job["result"];info["result"]={**r,"variants":[{**x,**{k:summary(x[k]) for k in ("all","dev","check")}} for x in r["variants"]]}
            return info
    @app.post("/api/klar-rgg-entry/start")
    def restart():return start()
    @app.get("/api/klar-rgg-entry/trades/{fname}")
    def trades(fname:str):
        with lock:
            allowed={x["trade_file"] for x in job.get("result",{}).get("variants",[])}|{x["trade_file"] for x in job.get("ab",{}).get("variants",[])}
            if fname not in allowed:return JSONResponse({"error":"Okänd variant"},status_code=404)
            return FileResponse(root/fname,media_type="application/json",filename=fname)
    @app.get("/klar-rgg-confirmation",response_class=HTMLResponse)
    def confirmation_page():return (ROOT/"klar-rgg-confirmation.html").read_text(encoding="utf-8")
    @app.get("/api/klar-rgg-confirmation")
    def confirmation_status():
        with lock:
            return dict(status="complete" if job.get("ab") else job["status"],done=job["done"],total=job["total"],usable=job["usable"],errors=len(job["errors"]),error=job.get("error"),result=job.get("ab"))
    @app.get("/api/klar-rgg-confirmation/export")
    def confirmation_export():
        with lock:return JSONResponse(job.get("ab",{}),headers={"Content-Disposition":"attachment; filename=klar-rgg-confirmation.json"})
    @app.get("/api/klar-rgg-entry/export")
    def export():
        with lock:return JSONResponse(job,headers={"Content-Disposition":"attachment; filename=klar-rgg-entry.json"})

    @app.get("/klar-indicator-lab",response_class=HTMLResponse)
    def indicator_page():return (ROOT/"klar-indicator-lab.html").read_text(encoding="utf-8")
    @app.get("/api/klar-indicator-lab")
    def indicator_status():
        with lock:
            return dict(status="complete" if job.get("indicator") else "error" if job.get("indicator_error") else job["status"],done=job["done"],total=job["total"],usable=job["usable"],errors=len(job["errors"]),error=job.get("indicator_error") or job.get("error"),result=job.get("indicator"))
    @app.get("/api/klar-indicator-lab/export")
    def indicator_export():
        with lock:return JSONResponse(job.get("indicator",{}),headers={"Content-Disposition":"attachment; filename=klar-indicator-lab.json"})
