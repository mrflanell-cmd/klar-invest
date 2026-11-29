import json, tempfile, gzip, datetime
from pathlib import Path
from app import red_worker

with tempfile.TemporaryDirectory() as folder:
    job=dict(folder=folder,status="running",total=0,done=0,rows=[],errors=[],note="",minimum=8,maximum=1000000,risk=150)
    red_worker(job,8,1000000,150)
    if job["status"]!="complete" or not job["rows"]:
        raise RuntimeError(str(job.get("error","No data")))
    summaries={}
    with gzip.open("quant-trades.jsonl.gz","wt",encoding="utf-8") as out:
        for name in job["rows"]:
            item=json.loads((Path(folder)/name).read_text())
            out.write(json.dumps(item,separators=(",",":"))+"\n")
            for method,rows in item["methods"].items():
                s=summaries.setdefault(method,dict(signals=0,filled=0,closed=0,wins=0,grossWin=0,grossLoss=0,net=0))
                for row in rows:
                    s["signals"]+=1
                    s["filled"]+=int("buy" in row)
                    if row["status"] in ("TP","SL"):
                        p=row["pnl"];s["closed"]+=1;s["wins"]+=int(p>0)
                        s["grossWin"]+=max(p,0);s["grossLoss"]+=max(-p,0);s["net"]+=p
    for s in summaries.values():
        s["winPct"]=100*s["wins"]/s["closed"] if s["closed"] else None
        s["profitFactor"]=s["grossWin"]/s["grossLoss"] if s["grossLoss"] else None
    meta={k:v for k,v in job.items() if k not in ("folder","rows")}
    meta["generated"]=datetime.datetime.now(datetime.timezone.utc).isoformat()
    meta["assumptions"]="5y daily; current universe; independent trades; no fees or capital cap; next-day limit or OPEN variant; conservative OHLC"
    Path("quant-latest.json").write_text(json.dumps(dict(meta=meta,summaries=summaries)),encoding="utf-8")
