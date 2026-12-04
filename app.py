import re, uuid, threading, datetime as dt, json, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from zoneinfo import ZoneInfo
from pathlib import Path
import requests
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, FileResponse
from pydantic import BaseModel

from community_auth import router as community_router

app=FastAPI(title="KLAR INVEST")
app.include_router(community_router)

@app.get("/assets/{image_name}")
def strategy_asset(image_name: str):
    """Serve published strategy illustrations."""
    from fastapi import HTTPException
    allowed = {"three-candle-method.svg", "silent-pulse-method.svg", "bearish-engulfing-method.svg", "green-inside-bar-method.svg", "bullish-engulfing-method.svg", "klar-inside-method.svg"}
    if image_name not in allowed:
        raise HTTPException(status_code=404, detail="Unknown asset")
    return FileResponse(Path(__file__).parent / "assets" / image_name,
                        media_type="image/svg+xml", headers={"Cache-Control":"public, max-age=300"})

JOBS={}
TZ=ZoneInfo("Europe/Stockholm")
class ScanOptions(BaseModel):
    market:str="SE"
    pattern:str="piercing"
    min_price:float=10
    max_price:float=800
    commodity_group:str="all"
    checkpoint:dict|None=None

# Curated exchange-traded futures universe. Price quotation units differ by contract.
COMMODITIES = [
    ("GC=F","Guld","metals","COMEX:GC1!","USD/oz"),
    ("SI=F","Silver","metals","COMEX:SI1!","USD/oz"),
    ("PL=F","Platina","metals","NYMEX:PL1!","USD/oz"),
    ("PA=F","Palladium","metals","NYMEX:PA1!","USD/oz"),
    ("HG=F","Koppar","metals","COMEX:HG1!","USD/lb"),
    ("CL=F","WTI råolja","energy","NYMEX:CL1!","USD/fat"),
    ("BZ=F","Brentolja","energy","ICEEUR:BRN1!","USD/fat"),
    ("NG=F","Naturgas","energy","NYMEX:NG1!","USD/MMBtu"),
    ("RB=F","Bensin RBOB","energy","NYMEX:RB1!","USD/gallon"),
    ("HO=F","Eldningsolja","energy","NYMEX:HO1!","USD/gallon"),
    ("ZW=F","Vete","grains","CBOT:ZW1!","US¢/bushel"),
    ("ZC=F","Majs","grains","CBOT:ZC1!","US¢/bushel"),
    ("ZS=F","Sojabönor","grains","CBOT:ZS1!","US¢/bushel"),
    ("ZO=F","Havre","grains","CBOT:ZO1!","US¢/bushel"),
    ("ZR=F","Ris","grains","CBOT:ZR1!","USD/cwt"),
    ("ZM=F","Sojamjöl","grains","CBOT:ZM1!","USD/short ton"),
    ("ZL=F","Sojaolja","grains","CBOT:ZL1!","US¢/lb"),
    ("KC=F","Kaffe","softs","ICEUS:KC1!","US¢/lb"),
    ("CC=F","Kakao","softs","ICEUS:CC1!","USD/ton"),
    ("SB=F","Socker","softs","ICEUS:SB1!","US¢/lb"),
    ("CT=F","Bomull","softs","ICEUS:CT1!","US¢/lb"),
    ("OJ=F","Apelsinjuice","softs","ICEUS:OJ1!","US¢/lb"),
    ("LE=F","Levande nötkreatur","livestock","CME:LE1!","US¢/lb"),
    ("GF=F","Ungnöt","livestock","CME:GF1!","US¢/lb"),
    ("HE=F","Grisar","livestock","CME:HE1!","US¢/lb"),
]

def commodity_universe(group="all"):
    if group not in ("all","metals","energy","grains","softs","livestock"):
        raise ValueError("Okänd råvarugrupp.")
    instruments = [
        {"ticker":ticker,"symbol":ticker,"name":name,"group":category,
         "tv_symbol":tv_symbol,"quote_unit":unit}
        for ticker,name,category,tv_symbol,unit in COMMODITIES
        if group=="all" or category==group
    ]
    return instruments, ("Utvalda råvaruterminer: "+str(len(instruments))+
        " instrument. Inte samtliga terminskontrakt på marknaden.")

def get_json_with_retries(url, params):
    last_error = None
    for attempt in range(4):
        try:
            response = requests.get(url, params=params, timeout=25)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < 3:
                time.sleep(attempt + 1)
    raise last_error

def first_north_sweden_universe():
    """Read only explicitly Swedish First North listings; report feed failures."""
    items, errors = [], []
    url = "https://api.nasdaq.com/api/nordic/screener/shares"
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json",
               "Origin": "https://www.nasdaq.com"}
    for page in range(1, 21):
        try:
            r = requests.get(url, params={"category": "FIRST_NORTH",
                "tableonly": "true", "page": page, "size": 100, "lang": "en"},
                headers=headers, timeout=18)
            r.raise_for_status()
            data = r.json().get("data") or {}
            listing = data.get("instrumentListing") or {}
            rows = listing.get("rows") or data.get("rows") or []
            if not isinstance(rows, list):
                raise ValueError("Okänt Nasdaq-format")
            if not rows:
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                cells = {str(k).lower(): (v.get("value", "") if isinstance(v, dict) else v)
                         for k, v in row.items()}
                country = " ".join(str(cells.get(k) or "") for k in
                    ("market", "marketname", "marketsegment", "marketsegmentname",
                     "exchange", "exchangename", "country", "countryname",
                     "listingmarket", "marketplace"))
                if not any(tag in country.lower() for tag in
                           ("sweden", "stockholm", "first north sweden")):
                    continue
                t = str(cells.get("symbol") or cells.get("ticker") or "").strip().upper()
                if not re.fullmatch(r"[A-Z0-9._ -]{1,24}", t):
                    continue
                symbol = t.replace(" ", "-").replace("_", "-").replace(".", "-") + ".ST"
                items.append({"ticker": t, "symbol": symbol,
                              "name": str(cells.get("name") or cells.get("companyname") or t),
                              "exchange": "FIRST_NORTH"})
            if len(rows) < 100:
                break
        except (requests.RequestException, ValueError, TypeError) as exc:
            errors.append(str(exc)[:120])
            break
    return list({item["symbol"]: item for item in items}.values()), errors

def tradingview_sweden_universe():
    """Supplement Swedish equity coverage from the live country scanner."""
    items, errors = [], []
    for offset in range(0, 10000, 250):
        try:
            response = requests.post("https://scanner.tradingview.com/sweden/scan",
                json={"filter":[{"left":"type","operation":"equal","right":"stock"}],
                      "columns":["name","description","exchange","type","currency"],
                      "sort":{"sortBy":"name","sortOrder":"asc"},"range":[offset,offset+250]},
                headers={"User-Agent":"Mozilla/5.0"},timeout=25)
            response.raise_for_status()
            payload=response.json()
            rows=payload.get("data",[])
            for row in rows:
                t,name,exchange,kind,currency=row["d"]
                if currency!="SEK" or kind!="stock": continue
                prefix=str(row.get("s","")).split(":")[0].upper()
                market={"OMXSTO":"OMXSTO","NGM":"NGM","SPOTLIGHT":"SPOTLIGHT","FIRSTNORTH":"FIRST_NORTH"}.get(prefix)
                if not market or not re.fullmatch(r"[A-Z0-9._ -]{1,24}",str(t).upper()): continue
                ticker=str(t).upper()
                items.append({"ticker":ticker,"symbol":re.sub(r"[ ._]","-",ticker)+".ST","name":name or ticker,"exchange":market})
            if len(rows)<250: break
        except Exception as exc:
            errors.append(str(exc)[:120])
            break
    return items, errors

def universe(market):
    if market == "COM":
        return commodity_universe("all")
    if market == "US":
        r = requests.get("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", timeout=25)
        r.raise_for_status()
        tickers = [line.split("|")[0] for line in r.text.splitlines()[1:] if "|" in line]
        return ([{"ticker":t,"symbol":t,"name":t} for t in tickers if re.fullmatch(r"[A-Z]{1,5}",t)],
                "Nasdaq-lista; NYSE och NYSE American ingår ännu inte.")
    items = []
    offset = 0
    expected = None
    error_text = ""
    while offset < 5000:
        try:
            data = get_json_with_retries(
                "https://datasets-server.huggingface.co/rows",
                {"dataset":"kjhq/Sweden-Stock-Symbols-and-Metadata",
                 "config":"default","split":"train","offset":offset,"length":100})
        except Exception as exc:
            error_text = "Datakällan misslyckades vid rad " + str(offset) + ": " + str(exc)[:90]
            break
        batch = data.get("rows", [])
        if not batch:
            break
        expected = data.get("num_rows_total")
        for row in batch:
            a = row.get("row", {})
            t = str(a.get("ticker", "")).strip().upper()
            if a.get("market") in ("OMXSTO", "NGM") and re.fullmatch(r"[A-Z0-9._-]{1,20}", t):
                items.append({"ticker":t,
                              "symbol":t.replace("_","-").replace(".","-")+".ST",
                              "name":str(a.get("name") or t), "exchange":a.get("market")})
        offset += len(batch)
        if expected is not None and offset >= expected:
            break
    full = not error_text and expected is not None and offset >= expected
    cache = Path("/tmp/klar_invest_se_universe.json")
    if full and items:
        try:
            cache.write_text(json.dumps(items,ensure_ascii=False),encoding="utf-8")
        except OSError:
            pass
    elif cache.exists():
        try:
            saved = json.loads(cache.read_text(encoding="utf-8"))
            if len(saved) > len(items):
                items = saved
                error_text += " Använder senast sparade instrumentlista."
        except (OSError, ValueError):
            pass
    if not items:
        # Older reference list; mark its limited coverage prominently.
        try:
            raw = requests.get("https://gist.githubusercontent.com/mtornwall/c015f508d6f08578797dbf2e596e4bea/raw/",timeout=18)
            raw.raise_for_status()
            for line in raw.text.splitlines():
                t = line.strip().lstrip("|").strip().upper()
                if re.fullmatch(r"[A-Z0-9-]{1,24}\.ST",t):
                    items.append({"ticker":t[:-3],"symbol":t,"name":t[:-3]})
            if items:
                error_text += " Reservlista från 2024, ej komplett."
        except requests.RequestException:
            pass
    live_items, live_errors = tradingview_sweden_universe()
    known = {x["symbol"] for x in items}
    items.extend(x for x in live_items if x["symbol"] not in known)
    error_text += " TradingView-tillägg: " + str(len(live_items)) + " instrument (före deduplicering). " + (" Flödesfel: " + "; ".join(live_errors) if live_errors else "")
    if not items:
        raise ValueError("Kunde inte hämta någon aktielista. Försök igen senare.")
    # Supplement the metadata feed with known Stockholm listings.
    for ticker, symbol, name in (
        ("LOOMIS", "LOOMIS.ST", "Loomis AB"),
        ("NOBA", "NOBA.ST", "NOBA Bank Group AB"),
        ("OCTV_SDB", "OCTV-SDB.ST", "Octave Intelligence SDB"),
        ("TRUE_B", "TRUE-B.ST", "Truecaller AB Class B"),
    ):
        if not any(x.get("symbol") == symbol for x in items):
            items.append({"ticker":ticker,"symbol":symbol,"name":name,"exchange":"OMXSTO"})
    # Augment with Nasdaq's live First North listings when the feed identifies Sweden.
    first_north, fn_errors = first_north_sweden_universe()
    existing = {item["symbol"] for item in items}
    for item in first_north:
        if item["symbol"] not in existing:
            items.append(item)
            existing.add(item["symbol"])
    if fn_errors or not first_north:
        error_text += " First North kunde inte verifieras via Nasdaq-flödet."
    note = ("Automatiskt hämtad OMXSTO- och NGM-lista (inklusive vissa tillväxtbolag); First North hämtas från Nasdaq när svensk marknad kan verifieras; Spotlight och fullständig täckning är INTE verifierade. Yahoo-kursdata kan saknas för NGM."
            if full else "BEGRÄNSAD TÄCKNING (OMXSTO/NGM): " + (error_text or "Aktielistan är ofullständig."))
    return list({item["symbol"]:item for item in items}.values()), note + " First North-tillägg: " + str(len(first_north)) + " instrument. " + error_text

from functools import lru_cache

def history(item,market,period=None):
    period=period or ("1y" if item.get("nova") or item.get("legend") else "3mo")
    zone=ZoneInfo("Europe/Stockholm" if market=="SE" else "America/New_York")
    now=dt.datetime.now(zone)
    # Refresh at the same daily-bar cutoff used by the original loader.
    cutoff=dt.time(18,15) if market=="SE" else dt.time(16,15)
    session=(str(now.date()),now.time()>=cutoff)
    return _history_cached(item["symbol"],market,period,session)

@lru_cache(maxsize=4096)
def _history_cached(symbol,market,period,session):
    item={"symbol":symbol}

    url="https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(item["symbol"],safe="")
    r=requests.get(url,params={"range":period or ("1y" if item.get("nova") or item.get("legend") else "3mo"),"interval":"1d"},headers={"User-Agent":"Mozilla/5.0"},timeout=12)
    r.raise_for_status()
    result=r.json().get("chart",{}).get("result") or []
    if not result:raise ValueError("Inga kursdata")
    d=result[0]
    raw_currency=d.get("meta",{}).get("currency")
    if market=="SE" and raw_currency!="SEK":raise ValueError("Fel valuta")
    if market=="US" and raw_currency!="USD":raise ValueError("Fel valuta")
    if market=="COM" and raw_currency not in ("USD","USX","USd"):raise ValueError("Råvaruvaluta ej verifierad: "+str(raw_currency))
    quote=d["indicators"]["quote"][0];bars=[]
    zone=ZoneInfo("Europe/Stockholm" if market=="SE" else "America/New_York")
    now=dt.datetime.now(zone)
    close_time=dt.time(18,15) if market=="SE" else dt.time(16,15)
    for ix,t in enumerate(d.get("timestamp",[])):
        vals=[quote[k][ix] for k in ("open","high","low","close")]
        if any(v is None for v in vals):continue
        o,h,l,c=vals
        if min(vals)<=0 or h<max(o,c) or l>min(o,c):continue
        date=dt.datetime.fromtimestamp(t,zone).date()
        # Futures can have overnight sessions; wait until the next calendar day
        # rather than mistaking a partially formed futures daily bar for a close.
        if market=="COM" and date>=now.date():
            continue
        if date>now.date() or (date==now.date() and now.time()<close_time):
            continue
        bars.append({"date":str(date),"open":o,"high":h,"low":l,"close":c})
    if len(bars)<3:raise ValueError("Otillräckliga dagskurser")
    return bars

def detect(bars,pattern,low,high):
    a,b,c=bars[-3:]
    if pattern=="dd7":
        # Original Double Seven: daily closes only. Trend filter Close > SMA200.
        # Entry signal: current Close is the lowest Close of current + previous 6 sessions.
        # Original exit is a rolling 7-session highest Close; no fixed SL/TP.
        if len(bars)<200:return None
        sma200=sum(x["close"] for x in bars[-200:])/200
        closes7=[x["close"] for x in bars[-7:]]
        if not (c["close"]>sma200 and c["close"]<=min(closes7)):return None
        return {"status":"BEKRÄFTAD","date":c["date"],"stop":None,"strategy":"dd7",
            "sma200":round(sma200,4),"entry":round(c["close"],4),"last_close":round(c["close"],4),
            "last_close_date":c["date"],"bars":bars[-7:],
            "exit_rule":"Sälj vid stängning när Close är högsta Close av de senaste 7 sessionerna."}
    if not low<=b["close"]<=high:return None
    def pierce(x,y):
        return x["close"]<x["open"] and y["close"]>y["open"] and y["open"]<x["close"] and y["close"]>x["close"] and y["close"]<x["open"]
    if pattern in ("legend_turtle","legend_livermore","legend_raschke","legend_oneil"):
        # Educational mechanical adaptations, not authenticated historical trading rules.
        if pattern=="legend_turtle":
            # Turtle-inspired 55-session high breakout, ATR(20) initial stop 2N.
            if len(bars)<57:return None
            prev=bars[-56:-1]
            breakout=max(x["high"] for x in prev)
            tr=[max(bars[i]["high"]-bars[i]["low"],abs(bars[i]["high"]-bars[i-1]["close"]),abs(bars[i]["low"]-bars[i-1]["close"])) for i in range(len(bars)-20,len(bars))]
            atr=sum(tr)/len(tr)
            if not (c["close"]>breakout and c["close"]>c["open"] and atr>0):return None
            entry=c["close"];stop=entry-2*atr
        elif pattern=="legend_livermore":
            # Livermore-inspired pivot breakout: 20-session high + SMA50 trend.
            if len(bars)<51:return None
            resistance=max(x["high"] for x in bars[-21:-1])
            sma50=sum(x["close"] for x in bars[-50:])/50
            if not (c["close"]>resistance and c["close"]>sma50 and c["close"]>c["open"]):return None
            entry=c["close"];stop=min(x["low"] for x in bars[-3:])
        elif pattern=="legend_oneil":
            # Price-only O'Neil-inspired breakout. Does not check CAN SLIM fundamentals.
            if len(bars)<202:return None
            resistance=max(x["high"] for x in bars[-51:-1])
            sma50=sum(x["close"] for x in bars[-50:])/50
            sma200=sum(x["close"] for x in bars[-200:])/200
            if not (c["close"]>resistance and c["close"]>sma50>sma200 and c["close"]>c["open"]):return None
            entry=c["close"];stop=min(x["low"] for x in bars[-10:])
        else:
            # Raschke-inspired false breakdown (2B-style reversal) on daily candles.
            if len(bars)<23:return None
            prior_low=min(x["low"] for x in bars[-22:-2])
            if not (b["low"]<prior_low and b["close"]>prior_low and c["close"]>b["high"]):return None
            entry=c["close"];stop=b["low"]
        if stop<=0 or entry<=stop:return None
        return {"status":"BEKRÄFTAD","date":c["date"],"stop":round(stop,4),"strategy":pattern,"sma200":None,"entry":round(entry,4),"last_close":round(c["close"],4),"last_close_date":c["date"],"bars":bars[-3:]}
    if pattern=="hidden_gate":
        # KLAR INVEST prototype, NOT Flux Charts CRT/FVG/OB implementation.
        # Reference candle a; candle b sweeps its low and reclaims the range;
        # candle c closes above b high. Entry is next-session limit at c close.
        if not (b["low"]<a["low"] and b["close"]>a["low"] and c["close"]>b["high"]):return None
        entry=c["close"]
        stop=b["low"]
        if entry<=stop:return None
        status="BEKRÄFTAD"
    elif pattern=="nova":
        # NOVA v1.0: a fixed, experimental 3-candle reversal with SMA200 filter.
        if len(bars)<203:return None
        sma200=sum(x["close"] for x in bars[-200:])/200
        if c["close"]<=sma200:return None
        ar=a["high"]-a["low"];br=b["high"]-b["low"]
        if ar<=0 or br<=0:return None
        red=a["close"]<a["open"] and (a["open"]-a["close"])/ar>=0.50
        pause=abs(b["close"]-b["open"])/br<=0.35
        confirm=c["close"]>c["open"] and c["close"]>(a["open"]+a["close"])/2 and c["close"]>b["high"]
        if not (red and pause and confirm):return None
        entry=c["close"]
        stop=min(a["low"],b["low"],c["low"])
        if entry<=stop:return None
        status="BEKRÄFTAD"
    elif pattern=="available_method":
        # TILLGÄNGLIG METOD: ONLY the three latest completed daily candles.
        red = bars[-3]
        middle = bars[-2]
        latest = bars[-1]
        confirmed = (
            red["close"] < red["open"]
            and middle["close"] > middle["open"]
            and middle["open"] < red["close"]
            and middle["close"] > red["close"]
            and middle["close"] < red["open"]
            and latest["close"] > latest["open"]
            and latest["close"] > red["open"]
        )
        if not confirmed:return None
        status="BEKRÄFTAD"
        entry=red["open"]
        stop=red["close"]
        if entry<=stop:return None
    elif pattern=="piercing":
        # LOCKED THREE CANDLE RULE:
        # a = Ljus 3 (tredje senaste), b = Ljus 2 (näst senaste), c = Ljus 1 (senaste).
        # Ljus 3: rött.
        # Ljus 2: grönt, öppnar under Ljus 3 Close, stänger över Ljus 3 Close
        #          men under Ljus 3 Open.
        # Ljus 1: grönt bekräftelseljus som stänger över Ljus 3 Open.
        candle3_red = a["close"] < a["open"]
        candle2_green = b["close"] > b["open"]
        candle2_opens_below_candle3_close = b["open"] < a["close"]
        candle2_closes_above_candle3_close = b["close"] > a["close"]
        candle2_closes_below_candle3_open = b["close"] < a["open"]
        candle1_confirms = c["close"] > c["open"] and c["close"] > a["open"]
        confirmed = (
            candle3_red
            and candle2_green
            and candle2_opens_below_candle3_close
            and candle2_closes_above_candle3_close
            and candle2_closes_below_candle3_open
            and candle1_confirms
        )
        if not confirmed:return None
        status="BEKRÄFTAD"
        entry=a["open"]
        stop=a["close"]
        if entry<=stop:return None
    elif pattern=="inside_bar":
        # Restored Green Inside Bar setup: candle c is green and fully inside mother candle b.
        # Entry is the direct upside breakout level; initial protection is the Inside Bar low.
        inside=c["high"]<b["high"] and c["low"]>b["low"]
        if not (inside and c["close"]>c["open"]):return None
        entry=c["high"]
        stop=c["low"]
        if entry<=stop:return None
        status="BEKRÄFTAD"
    elif pattern=="engulfing":
        if not (b["close"]<b["open"] and c["close"]>c["open"] and c["open"]<b["close"] and c["close"]>b["open"]):return None
        status="MÖNSTERTRÄFF";entry=b["open"]
    elif pattern=="hammer":
        body=abs(c["close"]-c["open"])
        if not(body>0 and min(c["open"],c["close"])-c["low"]>=2*body and c["high"]-max(c["open"],c["close"])<=body):return None
        status="MÖNSTERTRÄFF";entry=c["open"]
    else:return None
    return {"status":status,"date":c["date"],"stop":round(stop,4) if pattern in ("nova","hidden_gate","piercing","inside_bar","available_method") else round(b["low"],4),"strategy":pattern,"sma200":round(sma200,4) if pattern=="nova" else None,"entry":round(entry,4),"last_close":round(c["close"],4),"last_close_date":c["date"],"bars":bars[-3:]}

def do_scan(job_id,options):
    job=JOBS[job_id]
    try:
        if not job["items"]:
            items,note=(commodity_universe(options.commodity_group) if options.market=="COM"
                        else universe(options.market))
            job["items"]=items
            job["total"]=len(items)
            job["source_note"]=note
        already=set(job["completed_symbols"])
        pending=[it for it in job["items"] if it["ticker"] not in already]
        def scan_one(item):
            try:
                bars=history({**item,"nova":options.pattern=="nova"},options.market)
                lo=0 if options.market=="COM" else options.min_price
                hi=1e12 if options.market=="COM" else options.max_price
                return item,detect(bars,options.pattern,lo,hi),None
            except Exception as exc:
                return item,None,str(exc)[:100]
        with ThreadPoolExecutor(max_workers=5) as pool:
            for start in range(0,len(pending),5):
                if job["pause_requested"]:
                    job["state"]="paused"
                    break
                batch=pending[start:start+5]
                for f in as_completed([pool.submit(scan_one,item) for item in batch]):
                    item,match,error=f.result()
                    ticker=item["ticker"]
                    if ticker in already:continue
                    already.add(ticker)
                    job["completed_symbols"].append(ticker)
                    job["processed"]+=1
                    if error:
                        job["errors"]+=1
                        if len(job["error_examples"])<12:
                            job["error_examples"].append(ticker+": "+error)
                    else:
                        job["checked"]+=1
                        if match and options.pattern=="available_method":
                            # Final guard: never publish a stale/invalid Tillgänglig-metod hit.
                            mb=match.get("bars") or []
                            valid=(len(mb)==3
                                and mb[0]["close"] < mb[0]["open"]
                                and mb[1]["close"] > mb[1]["open"]
                                and mb[1]["open"] < mb[0]["close"]
                                and mb[1]["close"] > mb[0]["close"]
                                and mb[1]["close"] < mb[0]["open"]
                                and mb[2]["close"] > mb[2]["open"]
                                and mb[2]["close"] > mb[0]["open"]
                                and match["stop"] == round(mb[0]["close"],4))
                            # The hit must also use the latest completed Swedish session.
                            # Before today's close that means the previous weekday; after close, today.
                            if valid and options.market=="SE":
                                se_now=dt.datetime.now(ZoneInfo("Europe/Stockholm"))
                                se_close=dt.time(18,15)
                                required=se_now.date() if se_now.time()>=se_close else se_now.date()-dt.timedelta(days=1)
                                while required.weekday()>=5:
                                    required-=dt.timedelta(days=1)
                                try:
                                    valid=dt.date.fromisoformat(str(mb[2]["date"])) >= required
                                except (ValueError,TypeError,KeyError):
                                    valid=False
                            if not valid:match=None
                        if match:
                            match.update({"name":item["name"],"ticker":ticker,
                                "currency":"SEK" if options.market=="SE" else "USD",
                                "quote_unit":item.get("quote_unit","SEK" if options.market=="SE" else "USD"),
                                "tv":"https://www.tradingview.com/chart/?symbol="+
                                requests.utils.quote(item.get("tv_symbol",
                                    ("OMXSTO:" if options.market=="SE" else "NASDAQ:")+ticker),safe="")+"&interval=D"})
                            job["results"].append(match)
            else:
                job["state"]="done"
        if job["pause_requested"] and job["state"]!="done":
            job["state"]="paused"
    except Exception as exc:
        job["state"]="error"
        job["message"]=str(exc)

def new_job(options):
    cp=options.checkpoint if isinstance(options.checkpoint,dict) else {}
    items=cp.get("items",[])
    if not isinstance(items,list) or len(items)>15000:items=[]
    items=[{k:v for k,v in item.items() if k in ("ticker","symbol","name","quote_unit","tv_symbol","group")}
           for item in items if isinstance(item,dict) and isinstance(item.get("ticker"),str)
           and isinstance(item.get("symbol"),str) and len(item.get("symbol",""))<45]
    completed=cp.get("completed_symbols",[])
    known={item["ticker"] for item in items}
    completed=list(dict.fromkeys(x for x in completed if isinstance(x,str) and x in known)) if isinstance(completed,list) else []
    errors=max(0,min(len(completed),int(cp.get("errors",0) or 0)))
    results=cp.get("results",[])
    results=[r for r in results if isinstance(r,dict) and r.get("ticker") in known] if isinstance(results,list) else []
    examples=cp.get("error_examples",[])
    examples=[str(x)[:110] for x in examples[:12]] if isinstance(examples,list) else []
    job=str(uuid.uuid4())
    JOBS[job]={"state":"running","pause_requested":False,"total":len(items),
        "items":items,"completed_symbols":completed,"processed":len(completed),
        "checked":len(completed)-errors,"errors":errors,"error_examples":examples,
        "results":results,"message":"","source_note":str(cp.get("source_note",""))[:500],
        "options":options.model_dump(exclude={"checkpoint"})}
    threading.Thread(target=do_scan,args=(job,options),daemon=True).start()
    return job

@app.get("/",response_class=HTMLResponse)
def root():
    return Path("index.html").read_text(encoding="utf-8")

@app.get("/wisdom365.js")
def wisdom365_js():
    return FileResponse("wisdom365.js", media_type="application/javascript")

@app.get("/community", response_class=HTMLResponse)
def community_page():
    return Path("community.html").read_text(encoding="utf-8")

@app.get("/avanza", response_class=HTMLResponse)
def avanza_dashboard():
    return Path("avanza.html").read_text(encoding="utf-8")

@app.get("/community-avatars.js")
def community_avatars_js():
    return FileResponse("community-avatars.js",media_type="application/javascript",headers={"Cache-Control":"public, max-age=3600"})

@app.get("/avanza.js")
def avanza_js():
    return FileResponse("avanza.js",media_type="application/javascript",headers={"Cache-Control":"no-store"})



@app.get("/api/avanza-stock")
def avanza_stock(ticker:str, name:str=""):
    """Resolve a direct Avanza stock page only for an unambiguous ticker match."""
    symbol=re.sub(r"\\.ST$","",ticker.strip(),flags=re.I).upper().replace(".","-")
    if not symbol or len(symbol)>24 or not re.fullmatch(r"[A-Z0-9-]+",symbol):
        return {"url":None,"reason":"Ogiltig ticker"}
    headers={"User-Agent":"Mozilla/5.0","Accept":"application/json, text/html","Referer":"https://www.avanza.se/"}
    def norm(value):
        return re.sub(r"[^A-Z0-9]","",str(value or "").upper().replace(".ST",""))
    def walk(obj):
        if isinstance(obj,list):
            for item in obj:yield from walk(item)
        elif isinstance(obj,dict):
            yield obj
            for item in obj.values():
                if isinstance(item,(dict,list)):yield from walk(item)
    matches=set()
    def collect(data):
        for item in walk(data):
            candidates=[item.get(k) for k in ("tickerSymbol","ticker","symbol","shortName","shortCode")]
            if not any(norm(v)==norm(symbol) for v in candidates if isinstance(v,str)):continue
            path=item.get("path") or item.get("url") or ""
            if isinstance(path,str) and path.startswith("/") and not path.startswith("//") and ("/aktier/" in path or "/stock/" in path):
                matches.add("https://www.avanza.se"+path)
            elif isinstance(path,str) and path.startswith("https://www.avanza.se/") and ("/aktier/" in path or "/stock/" in path):
                matches.add(path)
            else:
                oid=str(item.get("orderbookId") or item.get("id") or "")
                if oid.isdigit() and len(oid)<16 and (item.get("instrumentType") in (None,"STOCK","stock") or item.get("type") in (None,"STOCK","stock")):
                    matches.add("https://www.avanza.se/aktier/om-aktien.html/"+oid)
    queries=list(dict.fromkeys([symbol,name.strip()])) if name.strip() else [symbol]
    for query in queries:
        try:
            response=requests.post("https://www.avanza.se/_api/search/filtered-search",
                json={"query":query,"searchFilter":{"types":["STOCK"]},"pagination":{"from":0,"size":100}},
                headers=headers,timeout=6)
            if response.ok:collect(response.json())
        except (requests.RequestException,ValueError,TypeError):
            pass
        try:
            response=requests.get("https://www.avanza.se/_api/search/search/"+requests.utils.quote(query,safe=""),
                headers=headers,timeout=6)
            if response.ok:collect(response.json())
        except (requests.RequestException,ValueError,TypeError):
            pass
    if len(matches)==1:return {"url":next(iter(matches)),"ticker":symbol}
    return {"url":None,"reason":"Ingen entydig direktlänk kunde verifieras hos Avanza"}

# Five-year, cached historical test. Results are illustrative historical simulations, never orders.
BACKTEST_CACHE={}
BACKTEST_LOCK=threading.Lock()
@app.get("/api/backtest")
def backtest(symbol:str,market:str="SE"):
    if market not in ("SE","US") or not re.fullmatch(r"[A-Za-z0-9.^=-]{1,35}",symbol):
        return {"error":"Ogiltigt instrument"}
    key=(symbol,market)
    with BACKTEST_LOCK:
        cached=BACKTEST_CACHE.get(key)
        if cached and time.time()-cached[0]<86400:return cached[1]
    try:
        yahoo_symbol=symbol
        if market=="SE" and not yahoo_symbol.upper().endswith(".ST"):
            yahoo_symbol=yahoo_symbol.replace("_","-").replace(".","-")+".ST"
        bars=history({"symbol":yahoo_symbol},market,"5y")
        strategies=("piercing","inside_bar","nova","dd7","hidden_gate")
        board=[]
        for strategy in strategies:
            trades=[];unfilled=0;ambiguous=0
            if strategy=="dd7":
                # Original DD7 is close-to-close and has no fixed stop/2R target.
                i=205
                while i<len(bars)-1:
                    signal=detect(bars[:i+1],"dd7",0,1e12,"green_low")
                    if not signal:
                        i+=1;continue
                    entry=float(signal["entry"]);exit_i=None
                    for j in range(i+1,len(bars)):
                        closes=[x["close"] for x in bars[j-6:j+1]]
                        if len(closes)==7 and bars[j]["close"]>=max(closes):
                            exit_i=j;break
                    if exit_i is None:break
                    ret=(bars[exit_i]["close"]/entry-1)*100
                    trades.append(ret)
                    i=exit_i+1
                wins=sum(v>0 for v in trades);losses=sum(v<=0 for v in trades)
                gross_win=sum(v for v in trades if v>0);gross_loss=-sum(v for v in trades if v<0)
                board.append({"strategy":"dd7","trades":len(trades),"wins":wins,
                    "win_rate":round(100*wins/len(trades),1) if trades else None,
                    "total_r":None,"total_return_pct":round(sum(trades),1),
                    "profit_factor":round(gross_win/gross_loss,2) if gross_loss>0 else None,
                    "unfilled":0,"ambiguous_conservative":0,"metric":"close_to_close_pct"})
                continue
            for i in range(205,len(bars)-1):
                signal=detect(bars[:i+1],strategy,0,1e12,"green_low")
                if not signal or signal.get("status")!="BEKRÄFTAD":continue
                entry=float(signal["entry"]);stop=float(signal["stop"])
                risk=entry-stop
                if risk<=0:continue
                # Signal at close of day i. Limit can fill only on later sessions.
                fill=None
                for j in range(i+1,min(i+6,len(bars))):
                    if bars[j]["low"]<=entry<=bars[j]["high"]:
                        fill=j;break
                    if bars[j]["open"]<entry:break # price gapped below stop/entry, no assumed fill
                if fill is None:
                    unfilled+=1;continue
                target=entry+2*risk;outcome=None
                for j in range(fill,min(fill+21,len(bars))):
                    bar=bars[j]
                    if bar["low"]<=stop and bar["high"]>=target:
                        ambiguous+=1;outcome=-1;break # conservative ambiguity
                    if bar["low"]<=stop:outcome=-1;break
                    if bar["high"]>=target:outcome=2;break
                if outcome is not None:trades.append(outcome)
            wins=sum(v>0 for v in trades);losses=sum(v<0 for v in trades)
            board.append({"strategy":strategy,"trades":len(trades),"wins":wins,
                "win_rate":round(100*wins/len(trades),1) if trades else None,
                "total_r":round(sum(trades),1),"profit_factor":round(2*wins/losses,2) if losses else None,
                "unfilled":unfilled,"ambiguous_conservative":ambiguous})
        eligible=[x for x in board if x["trades"]>=20 and x["profit_factor"] is not None]
        winner=max(eligible,key=lambda x:x["profit_factor"])["strategy"] if eligible else None
        result={"symbol":symbol,"market":market,"years":5,"bars":len(bars),"leaderboard":board,
            "historical_best":winner,"min_trades_for_ranking":20,
            "method":"Daily OHLC; limit valid for five sessions; 2R target, 1R stop; 20-session maximum hold; ambiguous stop/target days counted as losses; no fees, FX, slippage or dividends; unfinished trades excluded.",
            "warning":"Historiska simuleringar är ingen garanti. Ingen rekommendation om köp."}
        with BACKTEST_LOCK:BACKTEST_CACHE[key]=(time.time(),result)
        return result
    except Exception as exc:return {"error":"Backtest kunde inte slutföras: "+str(exc)[:140]}

@app.post("/api/scan")
def start(o:ScanOptions):
    if o.market not in ("SE","US","COM") or o.pattern not in ("piercing","engulfing","hammer","nova","hidden_gate","available_method","inside_bar","dd7","legend_livermore","legend_turtle","legend_oneil","legend_raschke"):
        return {"error":"Okända filter"}
    return {"job":new_job(o)}

@app.post("/api/scan/{job}/pause")
def pause(job:str):
    entry=JOBS.get(job)
    if entry is None:return {"state":"missing"}
    if entry["state"]=="running":
        entry["pause_requested"]=True
    return {"state":entry["state"],"pause_requested":entry["pause_requested"]}

@app.post("/api/scan/{job}/resume")
def resume(job:str):
    entry=JOBS.get(job)
    if entry is None:return {"state":"missing"}
    if entry["state"]=="paused":
        entry["pause_requested"]=False
        entry["state"]="running"
        o=ScanOptions(**entry["options"])
        threading.Thread(target=do_scan,args=(job,o),daemon=True).start()
    return {"state":entry["state"]}

@app.get("/api/scan/{job}")
def progress(job:str):
    return JOBS.get(job,{"state":"missing","message":"Sökningen finns inte på servern"})


# Independent foundation scanner: no trading patterns or order calculations.
class BasicScanOptions(BaseModel):
    nasdaq_stockholm: bool = True
    first_north: bool = True
    min_price: float = 10
    max_price: float = 1000
    ngm: bool = True
    spotlight: bool = True
    method: str = "two_candles"

BASIC_JOBS = {}

def matches_three_candles(bars):
    """Three completed daily bars: red, piercing green, green confirmation."""
    if len(bars) < 3:
        return False
    red, green, confirm = bars[-3:]
    return (
        red["close"] < red["open"]
        and green["close"] > green["open"]
        and green["open"] < red["close"]
        and green["close"] > red["close"]
        and green["close"] < red["open"]
        and confirm["close"] > confirm["open"]
        and confirm["close"] > red["open"]
    )

def rsi_with_sma_at_confirmation(bars, length=14, ma_length=14):
    """TradingView-style Wilder RSI(14), SMA(14) of RSI, on closed daily candles.
    Uses all supplied history for Wilder smoothing; no future candles.
    """
    closes = [float(bar["close"]) for bar in bars]
    if len(closes) < length + ma_length:
        return None
    changes = [closes[i] - closes[i-1] for i in range(1, len(closes))]
    gain = sum(max(x, 0) for x in changes[:length]) / length
    loss = sum(max(-x, 0) for x in changes[:length]) / length
    def value(g, l):
        if g == 0 and l == 0:
            return 50.0
        if l == 0:
            return 100.0
        if g == 0:
            return 0.0
        return 100.0 - 100.0 / (1.0 + g / l)
    values = [value(gain, loss)]
    for delta in changes[length:]:
        gain = (gain * (length - 1) + max(delta, 0)) / length
        loss = (loss * (length - 1) + max(-delta, 0)) / length
        values.append(value(gain, loss))
    if len(values) < ma_length:
        return None
    return values[-1], sum(values[-ma_length:]) / ma_length


def run_basic_scan(job_id, options):
    job = BASIC_JOBS[job_id]
    try:
        items, note = universe("SE")
        selected, seen = [], set()
        for item in items:
            exchange = item.get("exchange")
            if exchange == "OMXSTO" and not options.nasdaq_stockholm:
                continue
            if exchange == "FIRST_NORTH" and not options.first_north:
                continue
            if exchange == "NGM" and not options.ngm:
                continue
            if exchange not in ("OMXSTO", "FIRST_NORTH", "NGM"):
                continue
            symbol = item["symbol"]
            if symbol not in seen:
                selected.append(item)
                seen.add(symbol)
        job["market_counts"] = {
            "OMXSTO": sum(x.get("exchange") == "OMXSTO" for x in selected),
            "FIRST_NORTH": sum(x.get("exchange") == "FIRST_NORTH" for x in selected),
            "NGM": sum(x.get("exchange") == "NGM" for x in selected), "SPOTLIGHT": 0}
        job["total"] = len(selected)
        job["source_note"] = note
        if options.spotlight:
            job["warnings"].append("Spotlight saknar verifierad datakälla och ingår ännu inte i skanningen.")
        if options.ngm and not job["market_counts"]["NGM"]:
            job["warnings"].append("NGM saknar verifierade instrument i aktuell datakälla.")
        if options.first_north and not job["market_counts"]["FIRST_NORTH"]:
            job["warnings"].append("First North kunde inte hämtas eller verifieras. Täckningen är ofullständig.")
        if not selected:
            job["state"] = "error"
            job["message"] = "Inga verifierade instrument för valda marknader."
            return
        now = dt.datetime.now(TZ)
        required = now.date() if now.time() >= dt.time(18, 15) else now.date() - dt.timedelta(days=1)
        while required.weekday() >= 5:
            required -= dt.timedelta(days=1)
        job["required_date"] = str(required)
        def check(item):
            try:
                bars = history(item, "SE")
                last = bars[-1]
                if dt.date.fromisoformat(last["date"]) < required:
                    return item, None, "Inaktuell kurs (senast " + last["date"] + ")"
                return item, bars, None
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                return item, None, "Kurskälla HTTP " + str(status)
            except Exception as exc:
                return item, None, str(exc)[:100]
        with ThreadPoolExecutor(max_workers=5) as pool:
            for future in as_completed([pool.submit(check, item) for item in selected]):
                item, bars, error = future.result()
                job["processed"] += 1
                if error:
                    job["errors"] += 1
                    category = "inaktuell" if error.startswith("Inaktuell") else "saknad" if "404" in error else "annat"
                    job["error_categories"][category] += 1
                    if len(job["error_examples"]) < 15:
                        job["error_examples"].append(item["ticker"] + ": " + error)
                else:
                    last = bars[-1]
                    job["checked"] += 1
                    if options.min_price <= last["close"] <= options.max_price:
                        job["in_range"] += 1
                        candle = ("green" if last["close"] > last["open"] else
                                  "red" if last["close"] < last["open"] else "doji")
                        job["candle_counts"][candle] += 1
                        if candle == "doji":
                            job["doji_stocks"].append({"name": item["name"], "ticker": item["ticker"], "exchange": item["exchange"], "date": last["date"], "open": round(last["open"], 4), "close": round(last["close"], 4), "symbol": item["symbol"]})
                        red, piercing, confirmation = bars[-3:]
                        if red["close"] >= red["open"]:
                            continue
                        job["pattern_steps"]["red_first"] += 1
                        if not (piercing["close"] > piercing["open"]
                                and piercing["open"] <= red["close"]
                                and piercing["close"] > red["close"]
                                and piercing["close"] < red["open"]):
                            continue
                        job["pattern_steps"]["piercing_second"] += 1
                        confirmed = confirmation["close"] > red["open"]
                        rsi_info = None
                        if options.method == "silent_pulse":
                            # No doji: strictly green/below MA or red/above MA.
                            if not confirmed:
                                continue
                            rsi_info = rsi_with_sma_at_confirmation(bars)
                            if rsi_info is None:
                                job["rsi_missing"] += 1
                                continue
                            rsi, rsi_ma = rsi_info
                            rsi_pass = (
                                (confirmation["close"] > confirmation["open"] and rsi < rsi_ma)
                                or (confirmation["close"] < confirmation["open"] and rsi > rsi_ma)
                            )
                            if not rsi_pass:
                                job["rsi_rejected"] += 1
                                continue
                            job["rsi_approved"] += 1
                        if confirmed:
                            job["pattern_steps"]["confirmed_third"] += 1
                        job["results"].append({
                            "ticker": item["ticker"], "name": item["name"],
                            "symbol": item["symbol"], "exchange": item["exchange"],
                            "date": last["date"], "pattern": options.method,
                            "confirmed": confirmed,
                            "status": "BEKRÄFTAD" if confirmed else "EJ BEKRÄFTAD",
                            "confirmation_close": round(confirmation["close"], 4),
                            "confirmation_threshold": round(red["open"], 4),
                            "confirmation_color": "green" if confirmation["close"] > confirmation["open"] else "red" if confirmation["close"] < confirmation["open"] else "doji",
                            "rsi": round(rsi_info[0], 2) if rsi_info else None,
                            "rsi_ma": round(rsi_info[1], 2) if rsi_info else None,
                            "red_date": bars[-3]["date"], "piercing_date": bars[-2]["date"],
                            "entry": round(red["open"],4), "stop": round(red["close"],4),
                            "target_2r": round(red["open"]+2*(red["open"]-red["close"]),4),
                            "close": round(last["close"], 4),
                            "open": round(last["open"], 4),
                            "high": round(last["high"], 4), "low": round(last["low"], 4)
                        })
        job["results"].sort(key=lambda x: (not x["confirmed"], x["ticker"], x["exchange"]))
        job["state"] = "done"
    except Exception as exc:
        job["state"] = "error"
        job["message"] = str(exc)[:250]

@app.post("/api/basic-scan")
def start_basic_scan(o: BasicScanOptions):
    if o.method not in ("three_candles", "silent_pulse"):
        return {"error": "Okänd metod"}
    if not (o.nasdaq_stockholm or o.first_north or o.ngm or o.spotlight):
        return {"error": "Välj minst en marknad"}
    if not (0 <= o.min_price <= o.max_price <= 10000000):
        return {"error": "Ogiltigt prisintervall"}
    job_id = str(uuid.uuid4())
    BASIC_JOBS[job_id] = {"state":"running","total":0,"processed":0,
        "checked":0,"errors":0,"results":[],"doji_stocks":[],"error_examples":[],
        "source_note":"","message":"","warnings":[],"market_counts":{},
        "required_date":None,"in_range":0,"candle_counts":{"green":0,"red":0,"doji":0},
        "pattern_steps":{"red_first":0,"piercing_second":0,"confirmed_third":0},
        "error_categories":{"inaktuell":0,"saknad":0,"annat":0},
        "rsi_approved":0,"rsi_rejected":0,"rsi_missing":0}
    threading.Thread(target=run_basic_scan,args=(job_id,o),daemon=True).start()
    return {"job":job_id}

@app.get("/api/basic-scan/{job_id}")
def basic_scan_progress(job_id: str):
    return BASIC_JOBS.get(job_id, {"state":"missing","message":"Sökningen finns inte"})


def unified_patterns(bars):
    """Only the two approved daily signals, using completed OHLC bars."""
    out = []
    def valid_pair(red, green):
        return (
            red["open"] > red["close"]
            and green["close"] > green["open"]
            and green["open"] < red["close"]
            and red["close"] < green["close"] <= red["open"]
        )
    if len(bars) >= 2:
        red, green = bars[-2:]
        if valid_pair(red, green):
            out.append(("two_candles", red, green))
    if len(bars) >= 3:
        red, green, confirmation = bars[-3:]
        if (valid_pair(red, green)
                and confirmation["close"] > confirmation["open"]
                and confirmation["close"] > red["open"]):
            out.append(("klar_klick", red, confirmation))
    return out


def combined_confirmation(bars):
    if len(bars) < 3:
        return None
    red, green, third = bars[-3:]
    if not (red["open"] > red["close"] and green["close"] > green["open"]):
        return None
    if (green["open"] < red["close"] < green["close"] <= red["open"]
            and third["close"] > third["open"] and third["close"] > red["open"]):
        return red, "BEKRÄFTAD – KLICK"
    if (red["close"] <= green["open"] <= red["open"]
            and green["close"] > red["high"]
            and third["high"] < green["high"] and third["low"] > green["low"]):
        return red, "BEKRÄFTAD – INSIDE"
    return None


def red_green_pair(red, green):
    """Strict red-to-green reclaim, shared by weekly and daily checks."""
    return (red["close"] < red["open"]
            and green["close"] > green["open"]
            and green["open"] < red["close"]
            and green["close"] > red["close"])

def weekly_daily_reclaim(bars):
    """Last completed weekly red/green pair, then a daily pair in the following week.

    Weeks are ISO Monday-Sunday. Aggregate only fully completed prior weeks;
    the week containing the latest completed daily bar is the trigger week.
    """
    if len(bars) < 12:
        return None
    weeks = {}
    for bar in bars:
        day = dt.date.fromisoformat(bar["date"])
        monday = day - dt.timedelta(days=day.weekday())
        group = weeks.setdefault(monday, [])
        group.append(bar)
    current_week = dt.date.fromisoformat(bars[-1]["date"])
    current_week -= dt.timedelta(days=current_week.weekday())
    prior_weeks = sorted(k for k in weeks if k < current_week)
    if len(prior_weeks) < 2:
        return None
    w1, w2 = prior_weeks[-2:]
    if (w2 - w1).days != 7 or (current_week - w2).days != 7:
        return None
    def aggregate(group):
        return {"open":group[0]["open"], "close":group[-1]["close"],
                "high":max(x["high"] for x in group),
                "low":min(x["low"] for x in group)}
    red_week, green_week = aggregate(weeks[w1]), aggregate(weeks[w2])
    if not red_green_pair(red_week, green_week):
        return None
    current_days = weeks[current_week]
    if len(current_days) < 2:
        return None
    red_day, green_day = current_days[-2:]
    if not red_green_pair(red_day, green_day):
        return None
    return {"weekly_red_start":str(w1), "weekly_green_start":str(w2),
            "daily_red_date":red_day["date"], "daily_green_date":green_day["date"]}

def run_unified_scan(job_id, options):
    job = BASIC_JOBS[job_id]
    try:
        job["stage"] = "Hämtar instrumentlista från datakällorna (kan ta en stund)"
        items, note = universe("SE")
        job["stage"] = "Instrumentlista hämtad – kontrollerar dagskurser"
        allowed = set()
        if options.nasdaq_stockholm: allowed.add("OMXSTO")
        if options.first_north: allowed.add("FIRST_NORTH")
        if options.ngm: allowed.add("NGM")
        if options.spotlight: allowed.add("SPOTLIGHT")
        selected = list({x["symbol"]:x for x in items if x.get("exchange") in allowed}.values())
        job["total"] = len(selected)
        job["source_note"] = note
        job["diagnostics"] = {"LOOMIS": "Väntar på kurskontroll"}
        job["market_counts"] = {k:sum(x.get("exchange")==k for x in selected)
                                for k in ("OMXSTO","FIRST_NORTH","NGM","SPOTLIGHT")}
        if options.spotlight and not job["market_counts"].get("SPOTLIGHT"):
            job["warnings"].append("Spotlight: inga instrument hämtade; täckning saknas.")
        if options.first_north and not job["market_counts"]["FIRST_NORTH"]:
            job["warnings"].append("First North kunde inte verifieras; ofullständig täckning.")
        if not selected:
            raise ValueError("Inga instrument i de valda marknaderna.")
        # Match by completed bar position, never by a required calendar date.
        job["required_date"] = None
        job["warnings"].append("Senaste tillgängliga stängda dagsljus används; kontrollera signaldatum om kursdata är fördröjd.")
        def check(item):
            try:
                bars = history(item, "SE", "1mo")
                if not bars or len(bars) < 2:
                    return item,None,"Inga stängda dagsljus"
                return item,bars,None
            except Exception as exc:
                return item,None,str(exc)[:100]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for future in as_completed([pool.submit(check,item) for item in selected]):
                while job.get("state") == "paused":
                    time.sleep(0.25)
                if job.get("state") == "stopped":
                    break
                item,bars,error=future.result()
                job["processed"] += 1
                if item["ticker"] in ("LOOMIS","NOBA","OCTV_SDB","OCTV-SDB","TRUE_B"):
                    job["diagnostics"][item["ticker"]] = ("Kursfel: " + error) if error else (
                        "Senaste datum: " + bars[-1]["date"] + "; O/C: " +
                        str(round(bars[-2]["open"],2)) + "/" + str(round(bars[-2]["close"],2)) +
                        " → " + str(round(bars[-1]["open"],2)) + "/" + str(round(bars[-1]["close"],2)) +
                        "; tvåljusmatch: " + str(any(p[0]=="two_candles" for p in unified_patterns(bars))) +
                        "; bekräftad: " + str(any(p[0]=="klar_klick" for p in unified_patterns(bars))))
                if error:
                    job["errors"] += 1
                    if len(job["error_examples"]) < 15:
                        job["error_examples"].append(item["ticker"]+": "+error)
                    continue
                job["checked"] += 1
                last=bars[-1]
                if not options.min_price <= last["close"] <= options.max_price:
                    continue
                job["in_range"] += 1
                combined = combined_confirmation(bars)
                patterns = unified_patterns(bars)
                if combined:
                    patterns.append(("combined", combined[0], last))
                for method, red, signal in patterns:
                    entry, stop = red["open"], red["low"] if method == "combined" else red["close"]
                    if entry <= stop:
                        continue
                    confirmed = method in ("klar_klick", "combined")
                    job["results"].append({
                        "ticker":item["ticker"],"name":item["name"],
                        "symbol":item["symbol"],"exchange":item.get("exchange"),
                        "date":last["date"],"pattern":method,
                        "confirmed":confirmed,
                        "status":combined[1] if method == "combined" else "BEKRÄFTAD" if confirmed else "TVÅ LJUS – INVÄNTAR BEKRÄFTELSE",
                        "entry":round(entry,4),"stop":round(stop,4),
                        "target_2r":round(entry+2*(entry-stop),4),
                        "close":round(last["close"],4)
                    })
        job["results"].sort(key=lambda x:(x["pattern"],x["ticker"]))
        if job.get("state") != "stopped":
            job["state"]="done"
            job["stage"]="Scanning färdig"
    except Exception as exc:
        job["state"]="error"
        job["stage"]="Scanning misslyckades"
        job["message"]=str(exc)[:250]

@app.post("/api/unified-scan")
def start_unified_scan(o: BasicScanOptions):
    if not (o.nasdaq_stockholm or o.first_north or o.ngm):
        return {"error":"Välj minst en verifierad marknad"}
    if not (0 <= o.min_price <= o.max_price <= 10000000):
        return {"error":"Ogiltigt prisintervall"}
    job_id=str(uuid.uuid4())
    BASIC_JOBS[job_id]={"state":"running","total":0,"processed":0,"checked":0,
        "errors":0,"results":[],"error_examples":[],"diagnostics":{},"source_note":"",
        "message":"","stage":"Startar instrumenthämtning","warnings":[],"market_counts":{},"required_date":None,"in_range":0}
    threading.Thread(target=run_unified_scan,args=(job_id,o),daemon=True).start()
    return {"job":job_id}

@app.get("/api/unified-scan/{job_id}")
def unified_scan_progress(job_id: str):
    return BASIC_JOBS.get(job_id,{"state":"missing","message":"Sökningen finns inte"})

@app.post("/api/unified-scan/{job_id}/pause")
def unified_scan_pause(job_id: str):
    job = BASIC_JOBS.get(job_id)
    if job is None:
        return {"state":"missing"}
    if job.get("state") == "running":
        job["state"] = "paused"
        job["stage"] = "Scanning pausad"
    return {"state":job.get("state")}

@app.post("/api/unified-scan/{job_id}/resume")
def unified_scan_resume(job_id: str):
    job = BASIC_JOBS.get(job_id)
    if job is None:
        return {"state":"missing"}
    if job.get("state") == "paused":
        job["state"] = "running"
        job["stage"] = "Scanning fortsätter"
    return {"state":job.get("state")}

@app.post("/api/unified-scan/{job_id}/stop")
def unified_scan_stop(job_id: str):
    job = BASIC_JOBS.get(job_id)
    if job is None:
        return {"state":"missing"}
    if job.get("state") in ("running","paused"):
        job["state"] = "stopped"
        job["stage"] = "Scanning stoppad"
    return {"state":job.get("state")}

@app.get("/chart", response_class=HTMLResponse)
def chart_page():
    return Path(__file__).with_name("chart.html").read_text(encoding="utf-8")

@app.get("/api/chart")
def chart_data(symbol: str, interval: str = "1d"):
    from fastapi import HTTPException
    if not re.fullmatch(r"[A-Za-z0-9.^=\-]{1,32}", symbol) or interval not in ("5m","10m","15m","30m","60m","1d","1wk","1mo"):
        raise HTTPException(400, "Ogiltig symbol eller tidsram")
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(symbol.upper(),safe=""), params={"range":"5d" if interval in ("5m","10m","15m","30m") else "1mo" if interval=="60m" else "1y" if interval=="1d" else "5y","interval":"5m" if interval=="10m" else interval},headers={"User-Agent":"Mozilla/5.0"},timeout=15)
        r.raise_for_status()
        d=r.json()["chart"]["result"][0]
        q=d["indicators"]["quote"][0]
        bars=[]
        for i,t in enumerate(d["timestamp"]):
            o,h,l,c=[q[k][i] for k in ("open","high","low","close")]
            if any(v is None for v in (o,h,l,c)):continue
            bars.append({"time":t,"open":o,"high":h,"low":l,"close":c,"volume":q.get("volume",[None]*len(d["timestamp"]))[i]})
        if interval=="10m":
            grouped={}
            for b in bars:
                k=b["time"]//600*600
                if k not in grouped: grouped[k]={**b,"time":k}
                else:
                    a=grouped[k]; a["high"]=max(a["high"],b["high"]); a["low"]=min(a["low"],b["low"]); a["close"]=b["close"]; a["volume"]=(a["volume"] or 0)+(b["volume"] or 0)
            bars=list(grouped.values())
        return {"bars":bars,"currency":d["meta"].get("currency"),"symbol":symbol.upper()}
    except Exception:
        raise HTTPException(502,"Kursdata kunde inte hämtas. Kontrollera symbolen eller försök senare.")

@app.get("/api/chart-search")
def chart_search(q: str = ""):
    from fastapi import HTTPException
    q=q.strip()[:80]
    if len(q)<2: return {"results":[]}
    try:
        r=requests.get("https://query1.finance.yahoo.com/v1/finance/search",params={"q":q,"quotesCount":20,"newsCount":0,"lang":"sv-SE","region":"SE"},headers={"User-Agent":"Mozilla/5.0"},timeout=8)
        r.raise_for_status()
        rows=[{"symbol":x["symbol"],"name":x.get("longname") or x.get("shortname") or x["symbol"],"exchange":x.get("exchDisp","")} for x in r.json().get("quotes",[]) if x.get("quoteType")=="EQUITY" and x.get("symbol")]
        rows.sort(key=lambda x:not x["symbol"].endswith(".ST"))
        return {"results":rows[:12]}
    except Exception:
        raise HTTPException(502,"Aktiesökning tillfälligt otillgänglig")


# Independent Friday Low research scanner.
FRIDAY_JOBS = {}

def friday_stats(bars, minimum, maximum, color):
    counts = dict(n=0, hit=0, touch=0, gap=0, reclaim=0, above_close=0, penetration=0.0)
    for f,m in zip(bars,bars[1:]):
        fd,md = dt.date.fromisoformat(f["date"]),dt.date.fromisoformat(m["date"])
        if fd.weekday()!=4 or md-fd!=dt.timedelta(days=3) or not minimum<=f["close"]<=maximum:
            continue
        if color=="red" and f["close"]>=f["open"]: continue
        if color=="green" and f["close"]<=f["open"]: continue
        level=f["low"]; hit=m["low"]<=level
        counts["n"]+=1
        counts["hit"]+=int(hit)
        counts["touch"]+=int(m["low"]<=level<=m["high"])
        counts["gap"]+=int(m["open"]<level)
        counts["reclaim"]+=int(hit and m["close"]>level)
        counts["above_close"]+=int(m["close"]>f["close"])
        if hit: counts["penetration"]+=100*(level-m["low"])/level
    return counts

def friday_worker(job,minimum,maximum,color):
    try:
        items,note=universe("SE")
        items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note)
        if not items: raise ValueError("Ingen verifierad aktielista")
        def one(item):
            bars=history(item,"SE","5y")
            stats=friday_stats(bars,minimum,maximum,color)
            return {**stats,"ticker":item["ticker"],"symbol":item["symbol"],"first":bars[0]["date"],"last":bars[-1]["date"]}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures={pool.submit(one,x):x for x in items}
            for future in as_completed(futures):
                try: job["rows"].append(future.result())
                except Exception as exc: job["errors"].append(futures[future]["ticker"]+": "+str(exc)[:160])
                job["done"]+=1
        job["status"]="complete"
    except Exception as exc:
        job.update(status="error",error=str(exc))

@app.post("/api/friday-low")
def friday_start(minimum:float=10,maximum:float=250,color:str="all"):
    from fastapi import HTTPException
    if not 0<minimum<=maximum or color not in ("all","red","green"):
        raise HTTPException(400,"Ogiltiga filter")
    if any(j["status"]=="running" for j in FRIDAY_JOBS.values()):
        raise HTTPException(409,"En Friday Low-sökning pågår redan")
    if len(FRIDAY_JOBS)>=10: FRIDAY_JOBS.pop(next(iter(FRIDAY_JOBS)))
    key=uuid.uuid4().hex
    job=FRIDAY_JOBS[key]=dict(status="running",total=0,done=0,rows=[],errors=[],note="")
    threading.Thread(target=friday_worker,args=(job,minimum,maximum,color),daemon=True).start()
    return {"id":key}

@app.get("/api/friday-low/{key}")
def friday_result(key:str):
    from fastapi import HTTPException
    if key not in FRIDAY_JOBS: raise HTTPException(404,"Sökningen saknas")
    return FRIDAY_JOBS[key]

@app.get("/friday-low",response_class=HTMLResponse)
def friday_page():
    return Path(__file__).with_name("friday-low.html").read_text(encoding="utf-8")

# The Strat: range-based daily candle classification, independent of KLAR KLICK.
STRAT_JOBS={}
def strat_type(previous,current):
    up=current["high"]>previous["high"]
    down=current["low"]<previous["low"]
    return "3" if up and down else "2U" if up else "2D" if down else "1"

def strat_signal(bars):
    if len(bars)<4:return None
    types=[strat_type(x,y) for x,y in zip(bars[-4:-1],bars[-3:])]
    pattern="-".join(types)
    if pattern not in ("2D-1-2U","3-1-2U"):
        if types[-2:]!=["2D","2U"]:return None
        pattern="2D-2U"
    return dict(pattern=pattern,trigger=bars[-2]["high"],stop=bars[-2]["low"],close=bars[-1]["close"],date=bars[-1]["date"])

def strat_worker(job,minimum,maximum):
    try:
        items,note=universe("SE")
        items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note)
        if not items:raise ValueError("Ingen verifierad aktielista")
        def one(item):
            bars=history(item,"SE")
            if not minimum<=bars[-1]["close"]<=maximum:return None
            signal=strat_signal(bars)
            return {**signal,"ticker":item["ticker"],"symbol":item["symbol"]} if signal else None
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures={pool.submit(one,x):x for x in items}
            for f in as_completed(futures):
                try:
                    row=f.result()
                    if row:job["rows"].append(row)
                except Exception as exc:job["errors"].append(futures[f]["ticker"]+": "+str(exc)[:120])
                job["done"]+=1
        job["status"]="complete"
    except Exception as exc:job.update(status="error",error=str(exc))

@app.post("/api/the-strat")
def strat_start(minimum:float=10,maximum:float=250):
    from fastapi import HTTPException
    if not 0<minimum<=maximum:raise HTTPException(400,"Ogiltigt prisintervall")
    if any(j["status"]=="running" for j in STRAT_JOBS.values()):raise HTTPException(409,"Sökning pågår")
    if len(STRAT_JOBS)>=10:STRAT_JOBS.pop(next(iter(STRAT_JOBS)))
    key=uuid.uuid4().hex
    job=STRAT_JOBS[key]=dict(status="running",total=0,done=0,rows=[],errors=[],note="")
    threading.Thread(target=strat_worker,args=(job,minimum,maximum),daemon=True).start()
    return {"id":key}

@app.get("/api/the-strat/{key}")
def strat_result(key:str):
    from fastapi import HTTPException
    if key not in STRAT_JOBS:raise HTTPException(404,"Sökningen saknas")
    return STRAT_JOBS[key]

@app.get("/the-strat",response_class=HTMLResponse)
def strat_page():
    return Path(__file__).with_name("the-strat.html").read_text(encoding="utf-8")


# ROD 50 research: independent next-session limit simulations.
RED_JOBS={}
def red_test(bars, minimum, maximum, risk):
    import math
    names=["ROD"+str(f) for f in range(10,101,10)]+["ROD25","ROD75","KLAR KLICK","THE STRAT EOD"]
    for family in ("ENGULFING","INSIDE BREAK","SWEEP","GAP RECLAIM","MOMENTUM","FRIDAY LOW","PIERCING"):
        for rr in (1,2,3): names.append(f"{family} {rr}R")
    out={n:[] for n in names}
    ema={}
    for i in range(len(bars)):
        close=bars[i]["close"]
        for n in (5,9,10,20,21,50,100,200):
            ema[n]=close if n not in ema else ema[n]+2/(n+1)*(close-ema[n])
        if i<3:continue
        features={}
        for n in (5,9,10,20,21,50,100,200):
            if i+1>=n:
                features["EMA"+str(n)]=round(ema[n],6)
                features["SMA"+str(n)]=round(sum(z["close"] for z in bars[i-n+1:i+1])/n,6)
        for n in (7,9,14,21):
            if i>=n:
                changes=[bars[k]["close"]-bars[k-1]["close"] for k in range(i-n+1,i+1)]
                gain=sum(max(v,0) for v in changes); loss=sum(max(-v,0) for v in changes)
                features["RSI_simple"+str(n)]=round(100*gain/(gain+loss),4) if gain+loss else 50
                features["ATR_simple"+str(n)]=round(sum(max(bars[k]["high"]-bars[k]["low"],abs(bars[k]["high"]-bars[k-1]["close"]),abs(bars[k]["low"]-bars[k-1]["close"])) for k in range(i-n+1,i+1))/n,6)

        p,a,b,c=bars[i-3:i+1]
        if not minimum<=c["close"]<=maximum:continue
        setups=[]
        o,s=a["open"],a["close"]
        if o>s and b["close"]>b["open"] and c["close"]>c["open"]:
            for f in sorted(set(range(10,101,10))|{25,75}):setups.append(("ROD"+str(f),s+(o-s)*f/100,s,o+2*(o-s)))
            if b["open"]<s<b["close"]<=o and c["close"]>o and c["close"]>b["close"]:
                setups.append(("KLAR KLICK",o,s,o+2*(o-s)))
        if strat_signal(bars[i-3:i+1]) and c["close"]>b["high"]:
            e,sl=b["high"],b["low"]
            if e>sl:setups.append(("THE STRAT EOD",e,sl,e+2*(e-sl)))
        candidates=[]
        if b["close"]<b["open"] and c["close"]>c["open"] and c["open"]<=b["close"] and c["close"]>=b["open"]: candidates.append(("ENGULFING",b["open"],min(b["low"],c["low"])))
        if b["high"]<=a["high"] and b["low"]>=a["low"] and c["close"]>b["high"]: candidates.append(("INSIDE BREAK",b["high"],b["low"]))
        if c["low"]<b["low"] and c["close"]>b["low"]: candidates.append(("SWEEP",b["low"],c["low"]))
        if c["open"]<b["low"] and c["close"]>b["low"]: candidates.append(("GAP RECLAIM",b["low"],c["low"]))
        if i>=20 and c["close"]>max(z["high"] for z in bars[i-20:i]): candidates.append(("MOMENTUM",max(z["high"] for z in bars[i-20:i]),c["low"]))
        if dt.date.fromisoformat(c["date"]).weekday()==4: candidates.append(("FRIDAY LOW",c["low"],c["low"]-(c["high"]-c["low"])))
        if b["close"]<b["open"] and c["close"]>c["open"] and c["open"]<b["close"] and (b["open"]+b["close"])/2<c["close"]<b["open"]: candidates.append(("PIERCING",b["close"]+(b["open"]-b["close"])/2,min(b["low"],c["low"])))
        for family,e,sl in candidates:
            if e>sl>0:
                for rr in (1,2,3): setups.append((f"{family} {rr}R",e,sl,e+rr*(e-sl)))
        base=list(setups)
        for n,e,sl,tp in base:
            if i+1<len(bars):
                op=bars[i+1]["open"]
                if op>sl:
                    setups.append((n+" OPEN",op,sl,op+(op-sl)*(tp-e)/(e-sl)))
        for n,e,sl,tp in setups:
            out.setdefault(n,[])
            if e<=sl:continue
            row=dict(signal=c["date"],entry=e,stop=sl,target=tp,status="pending",pnl=0,R=0,ambiguous=False,signalClose=c["close"],features=features)
            out[n].append(row)
            if i+1==len(bars):continue
            d=bars[i+1]
            if d["open"]<=sl:row["status"]="gap_below_stop";continue
            if d["low"]>e:row["status"]="missed";continue
            fill=min(e,d["open"])
            qty=math.floor(risk/(e-sl))
            if qty<1:row["status"]="size_zero";continue
            row.update(fill=fill,buy=d["date"],qty=qty,capital=qty*fill,status="open")
            for j in range(i+1,len(bars)):
                z=bars[j]
                stop=z["low"]<=sl
                target=z["high"]>=tp
                # On a limit-fill day the high may precede the fill.
                if j==i+1 and d["open"]>e and target:
                    row["ambiguous"]=True
                    target=False
                if j>i+1 and z["open"]<=sl:price=z["open"];status="SL"
                elif j>i+1 and z["open"]>=tp:price=z["open"];status="TP"
                elif stop:price=sl;status="SL";row["ambiguous"] |= target
                elif target:price=tp;status="TP"
                else:continue
                pnl=(price-fill)*qty
                row.update(status=status,sell=z["date"],exit=price,pnl=round(pnl,4),R=round(pnl/risk,6),days=j-i)
                break
            if row["status"]=="open":row["unrealized"]=round((bars[-1]["close"]-fill)*qty,4)
    return out

def red_worker(job,minimum,maximum,risk):
    try:
        items,note=universe("SE")
        items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note)
        if not items:raise ValueError("Ingen aktielista")
        def one(item):
            bars=history(item,"SE","5y")
            return dict(ticker=item["ticker"],first=bars[0]["date"],last=bars[-1]["date"],bars=len(bars),methods=red_test(bars,minimum,maximum,risk))
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures={pool.submit(one,x):x for x in items}
            for f in as_completed(futures):
                try:result=f.result(); folder=Path(job["folder"]); path=folder / (str(job["done"])+".json"); path.write_text(json.dumps(result),encoding="utf-8"); job["rows"].append(path.name)
                except Exception as exc:job["errors"].append(futures[f]["ticker"]+": "+str(exc)[:150])
                futures.pop(f,None)
                job["done"]+=1
        job["status"]="complete"
    except Exception as exc:job.update(status="error",error=str(exc))

@app.post("/api/red50")
def red_start(minimum:float=8,maximum:float=1000000,risk:float=150):
    from fastapi import HTTPException
    if not 0<minimum<=maximum or not 0<risk<=100000:raise HTTPException(400,"Ogiltiga inställningar")
    for key,j in RED_JOBS.items():
        if j["status"]=="running":return {"id":key,"resumed":True}
    RED_JOBS.clear()
    key=uuid.uuid4().hex
    import tempfile
    folder=tempfile.mkdtemp(prefix="quant-")
    job=RED_JOBS[key]=dict(folder=folder,status="running",total=0,done=0,rows=[],errors=[],note="",minimum=minimum,maximum=maximum,risk=risk)
    threading.Thread(target=red_worker,args=(job,minimum,maximum,risk),daemon=True).start()
    return {"id":key}

@app.get("/api/red50/{key}")
def red_result(key:str):
    from fastapi import HTTPException
    if key not in RED_JOBS:raise HTTPException(404,"Backtest saknas")
    j=RED_JOBS[key]
    return {k:v for k,v in j.items() if k not in ("rows","folder")} | {"rowCount":len(j["rows"])}

@app.get("/api/red50/{key}/rows")
def red_rows(key:str, offset:int=0):
    from fastapi import HTTPException
    j=RED_JOBS.get(key)
    if not j:raise HTTPException(404,"Backtest saknas")
    if offset<0:raise HTTPException(400,"Ogiltig offset")
    return {"rows":[json.loads((Path(j["folder"])/name).read_text(encoding="utf-8")) for name in j["rows"][offset:offset+5]]}

@app.get("/red50",response_class=HTMLResponse)
def red_page():
    return Path(__file__).with_name("red50.html").read_text(encoding="utf-8")

@app.get("/api/red50-current")
def red_current():
    return {"id":next(iter(RED_JOBS),None)}



# Adaptive Reward: chronological portfolio-independent daily replay.
ADAPT_JOBS={}
def adaptive_replay(data, risk, minimum, maximum, up, down, fixed=None):
    import math
    from collections import defaultdict
    days=defaultdict(list)
    for ticker,bars in data.items():
        for i,z in enumerate(bars): days[z["date"]].append((ticker,i,z))
    reward=2.0 if fixed is None else fixed
    pending={}; active={}; trades=[]; equity=peak=dd=0
    for date, entries in sorted(days.items()):
        closed=[]
        for ticker,i,z in sorted(entries):
            if ticker in pending:
                e,sl,rr,signal=pending.pop(ticker)
                if z["open"]>sl and z["low"]<=e:
                    fill=min(e,z["open"]); qty=math.floor(risk/(e-sl))
                    if qty>0: active[ticker]=dict(ticker=ticker,signal=signal,buy=date,fill=fill,stop=sl,target=fill+rr*(fill-sl),reward=rr,qty=qty,limit=e)
            if ticker in active:
                t=active[ticker]; sl=t["stop"]; tp=t["target"]
                if t["buy"]!=date and z["open"]<=sl: status,price="SL",z["open"]
                elif t["buy"]!=date and z["open"]>=tp: status,price="TP",z["open"]
                elif z["low"]<=sl: status,price="SL",sl
                elif z["high"]>=tp and (t["buy"]!=date or z["open"]<=t["limit"]): status,price="TP",tp
                else: continue
                t.update(sell=date,status=status,exit=price,pnl=round((price-t["fill"])*t["qty"],4))
                closed.append(t); del active[ticker]
        for t in sorted(closed,key=lambda t:t["ticker"]):
            trades.append(t); equity+=t["pnl"]
            if fixed is None: reward=round(max(1,min(3,reward+(up if t["status"]=="TP" else -down))),6)
        peak=max(peak,equity); dd=max(dd,peak-equity)
        for ticker,i,c in entries:
            if ticker in active or i<2 or not minimum<=c["close"]<=maximum:continue
            a,b,c=data[ticker][i-2:i+1]; o,s=a["open"],a["close"]
            if o>s>0 and b["close"]>b["open"] and b["open"]<s<b["close"]<=o and c["close"]>c["open"] and c["close"]>max(o,b["close"]):
                pending[ticker]=(o,s,reward,date)
    wins=[t for t in trades if t["pnl"]>0]; losses=[t for t in trades if t["pnl"]<0]
    gross=sum(t["pnl"] for t in wins); loss=-sum(t["pnl"] for t in losses)
    return dict(summary=dict(closed=len(trades),winPct=100*len(wins)/len(trades) if trades else None,net=round(equity,2),profitFactor=gross/loss if loss else None,drawdown=round(dd,2),open=len(active),pending=len(pending),finalReward=reward),trades=trades,openTrades=list(active.values()))

def adaptive_worker(job,minimum,maximum,risk):
    try:
        items,note=universe("SE"); items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note); data={}
        def one(x):return history(x,"SE","5y")
        with ThreadPoolExecutor(max_workers=4) as pool:
            fs={pool.submit(one,x):x for x in items}
            for f in as_completed(fs):
                ticker=fs[f]["ticker"]
                try:
                    bars=f.result()
                    if not bars:raise ValueError("Ingen kursdata")
                    data[ticker]=bars
                except Exception as e:job["errors"].append(ticker+": "+str(e)[:150])
                job["done"]+=1
        if not data:raise ValueError("Ingen kursdata")
        job["status"]="calculating"
        models={}
        for name,u,d,fixed in [("Original 2R",0,0,2),("Fast 1R",0,0,1),("Fast 1.25R",0,0,1.25),("Fast 1.5R",0,0,1.5),("A",.1,.1,None),("B",.2,.2,None),("C Hybrid",.1,.2,None),("D Hybrid",.2,.1,None)]:
            models[name]=adaptive_replay(data,risk,minimum,maximum,u,d,fixed)
        report=dict(meta=dict(minimum=minimum,maximum=maximum,risk=risk,coverage={k:[v[0]["date"],v[-1]["date"],len(v)] for k,v in data.items()},errors=job["errors"],assumptions="5y daily; green confirmation; next-session limit at red open; stop red close; target from actual fill; one open trade per ticker; global reward updated after daily exits in ticker order; no capital cap or costs; stop first on ambiguous bars; current universe"),models=models)
        Path(job["file"]).write_text(json.dumps(report),encoding="utf-8")
        job["summaries"]={k:v["summary"] for k,v in models.items()};job["status"]="complete"
    except Exception as e:job.update(status="error",error=str(e))

@app.post("/api/adaptive")
def adaptive_start(minimum:float=8,maximum:float=1000000,risk:float=150):
    from fastapi import HTTPException
    import tempfile
    if not 0<minimum<=maximum or not 0<risk<=100000:raise HTTPException(400,"Ogiltiga inställningar")
    for key,j in ADAPT_JOBS.items():
        if j["status"] in ("running","calculating"):return {"id":key}
    key=uuid.uuid4().hex
    job=ADAPT_JOBS[key]=dict(status="running",total=0,done=0,errors=[],file=str(Path(tempfile.mkdtemp())/"adaptive-reward.json"))
    threading.Thread(target=adaptive_worker,args=(job,minimum,maximum,risk),daemon=True).start()
    return {"id":key}

@app.get("/api/adaptive-current")
def adaptive_current():return {"id":next(reversed(ADAPT_JOBS),None)}

@app.get("/api/adaptive/{key}")
def adaptive_status(key:str):
    from fastapi import HTTPException
    if key not in ADAPT_JOBS:raise HTTPException(404,"Backtest saknas")
    return {k:v for k,v in ADAPT_JOBS[key].items() if k!="file"}

@app.get("/api/adaptive/{key}/download")
def adaptive_download(key:str):
    from fastapi import HTTPException
    j=ADAPT_JOBS.get(key)
    if not j or j["status"]!="complete":raise HTTPException(404,"Resultat saknas")
    return FileResponse(j["file"],media_type="application/json",filename="adaptive-reward.json")

@app.get("/adaptive",response_class=HTMLResponse)
def adaptive_page():return Path(__file__).with_name("adaptive.html").read_text(encoding="utf-8")

@app.get("/api/red50/{key}/download")
def red_download(key:str):
    from fastapi import HTTPException
    from fastapi.responses import StreamingResponse
    j=RED_JOBS.get(key)
    if not j or j["status"]!="complete":raise HTTPException(404,"Resultat saknas")
    def stream():
        yield '{"meta":'+json.dumps({k:v for k,v in j.items() if k not in ("rows","folder")})+',"rows":['
        for i,name in enumerate(j["rows"]):
            if i:yield ","
            yield (Path(j["folder"])/name).read_text(encoding="utf-8")
        yield "]}"
    return StreamingResponse(stream(),media_type="application/json",headers={"Content-Disposition":'attachment; filename="quant-lab-backtest.json"'})


# Aktiepris 2R: separate historical replay, same signal and budget for both models.
PRICE_JOBS={}
PRICE_LOCK=threading.Lock()

def price_replay(bars, model):
    import math
    trades=[]; active=None; pending=None
    for i,z in enumerate(bars):
        if pending:
            e,body,green_low,signal=pending; pending=None
            if z["low"]<=e:
                fill=min(e,z["open"]); qty=math.floor(2500/fill)
                if qty:
                    risk=fill if model=="AKTIEPRIS 2R" else qty*(fill-(green_low if model=="GRÖN LOW 2R" else body))
                    if risk>0:
                        active=dict(signal=signal,buy=z["date"],fill=fill,qty=qty,capital=qty*fill,risk=risk,stop=fill-risk/qty,target=fill+2*risk/qty,limit=e,status="open")
        if active:
            t=active; sl=t["stop"]; tp=t["target"]; first=t["buy"]==z["date"]
            hit_sl=z["low"]<=sl; hit_tp=z["high"]>=tp
            price=None
            if not first and z["open"]<=sl: price=z["open"]; status="SL"
            elif not first and z["open"]>=tp: price=z["open"]; status="TP"
            elif hit_sl: price=sl; status="SL"
            elif hit_tp and (not first or z["open"]<=t["limit"]): price=tp; status="TP"
            if price is not None:
                t.update(sell=z["date"],exit=price,status=status,pnl=round((price-t["fill"])*t["qty"],6),ambiguous=hit_sl and hit_tp)
                trades.append(t); active=None
        if not active and i>=2 and 10<=z["close"]<=250:
            for name,red,confirmation in unified_patterns(bars[i-2:i+1]):
                if name=="klar_klick": pending=(red["open"],red["close"],bars[i-1]["low"],z["date"])
    if active:
        active["unrealized"]=round((bars[-1]["close"]-active["fill"])*active["qty"],6)
        trades.append(active)
    return trades

def price_summary(rows):
    closed=[t for t in rows if t["status"]!="open"]
    wins=[t for t in closed if t["pnl"]>0]; losses=[t for t in closed if t["pnl"]<0]
    gross=sum(t["pnl"] for t in wins); loss=-sum(t["pnl"] for t in losses)
    daily={}
    for t in closed: daily[t["sell"]]=daily.get(t["sell"],0)+t["pnl"]
    eq=peak=dd=0
    for day in sorted(daily):
        eq+=daily[day]; peak=max(peak,eq); dd=max(dd,peak-eq)
    return dict(closed=len(closed),wins=len(wins),losses=len(losses),winPct=round(100*len(wins)/len(closed),2) if closed else None,net=round(eq,2),profitFactor=round(gross/loss,3) if loss else None,drawdown=round(dd,2),open=len(rows)-len(closed))

def price_worker(job):
    try:
        items,note=universe("SE")
        items=list({x["symbol"]:x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")}.values())
        job.update(total=len(items),note=note)
        if not items: raise ValueError("Ingen aktielista")
        models={k:[] for k in ("AKTIEPRIS 2R","KLAR KLICK 2R","GRÖN LOW 2R")}; coverage={}
        with ThreadPoolExecutor(max_workers=4) as pool:
            fs={pool.submit(history,x,"SE","5y"):x for x in items}
            for f in as_completed(fs):
                item=fs[f]; ticker=item["symbol"]
                try:
                    bars=f.result(); coverage[ticker]=[bars[0]["date"],bars[-1]["date"],len(bars)]
                    for name,rows in models.items():
                        rows.extend(dict(t,ticker=ticker) for t in price_replay(bars,name))
                except Exception as e: job["errors"].append(ticker+": "+str(e)[:150])
                job["done"]+=1
        if not coverage: raise ValueError("Ingen kursdata")
        report={}
        for name,rows in models.items():
            bands={}
            for lo,hi in [(0,25),(25,50),(50,100),(100,150),(150,250),(250,float("inf"))]:
                bands[str(lo)+"–"+str(hi)]=price_summary([t for t in rows if lo<=t["fill"]<hi])
            report[name]=dict(summary=price_summary(rows),bands=bands,trades=rows)
        payload=dict(models=report,coverage=coverage,errors=job["errors"],note=note,assumptions="Current Stockholm/First North universe, 5y daily, signal close 10–250 SEK, next day only limit red open, actual fill sets quantity and risk, one active trade per ticker/model, stop first on ambiguous bars, no costs or portfolio cap, realized daily drawdown, no tick rounding; survivorship bias possible.")
        Path(job["file"]).write_text(json.dumps(payload),encoding="utf-8")
        job.update(status="complete",results={k:dict(summary=v["summary"],bands=v["bands"]) for k,v in report.items()},covered=len(coverage))
    except Exception as e: job.update(status="error",error=str(e))

@app.post("/api/price2r")
def price_start():
    import tempfile
    with PRICE_LOCK:
        for key,j in PRICE_JOBS.items():
            if j["status"]=="running": return {"id":key}
        key=uuid.uuid4().hex
        job=PRICE_JOBS[key]=dict(status="running",total=0,done=0,errors=[],file=str(Path(tempfile.mkdtemp())/"aktiepris-2r.json"))
        threading.Thread(target=price_worker,args=(job,),daemon=True).start()
        return {"id":key}

@app.get("/api/price2r/current")
def price_current(): return {"id":next(reversed(PRICE_JOBS),None)}

@app.get("/api/price2r/{key}")
def price_status(key:str):
    from fastapi import HTTPException
    if key not in PRICE_JOBS: raise HTTPException(404,"Backtest saknas")
    return {k:v for k,v in PRICE_JOBS[key].items() if k!="file"}

@app.get("/api/price2r/{key}/download")
def price_download(key:str):
    from fastapi import HTTPException
    j=PRICE_JOBS.get(key)
    if not j or j["status"]!="complete": raise HTTPException(404,"Resultat saknas")
    return FileResponse(j["file"],media_type="application/json",filename="aktiepris-2r.json")

@app.get("/price2r",response_class=HTMLResponse)
def price_page(): return Path(__file__).with_name("price2r.html").read_text(encoding="utf-8")


# KLAR INSIDE: shared scanner and historical signal.
def inside_signal(bars):
    if len(bars)<3: return None
    a,b,c=bars[-3:]
    if (a["open"]>a["close"] and b["close"]>b["open"]
        and a["close"]<=b["open"]<=a["open"] and b["close"]>a["high"]
        and c["open"]>c["close"] and b["low"]<c["low"]
        and c["high"]<b["high"]):
        return a["open"],a["low"]

def lab_models():
    filters=["Ingen SMA"]+[f"SMA {n} {side}" for n in (20,50,200) for side in ("över","under")]
    return [(v,f,rr,e,sl) for v in ("KLAR KLICK","A röd","A grön","A alla","B röd","B grön","B alla","C röd","C grön","C alla") for f in filters for rr in range(2,11) for e in ("Open1","50%") for sl in ("Close1","Low1","Low2")]

def inside_variants(bars):
    filters=["Ingen SMA"]+[f"SMA {n} {side}" for n in (20,50,200) for side in ("över","under")]
    signals={(v,f):{} for v in ("KLAR KLICK","A röd","A grön","A alla","B röd","B grön","B alla","C röd","C grön","C alla") for f in filters}
    sums=[0.0]
    for z in bars: sums.append(sums[-1]+z["close"])
    for i in range(2,len(bars)):
        a,b,c=bars[i-2:i+1]
        variants=[]
        if any(p[0]=="klar_klick" for p in unified_patterns(bars[i-2:i+1])):
            variants.append("KLAR KLICK")
        if (a["open"]>a["close"] and b["close"]>b["open"] and a["close"]<=b["open"]<=a["open"] and b["close"]>a["high"] and b["low"]<c["low"] and c["high"]<b["high"]):
            color="röd" if c["open"]>c["close"] else "grön" if c["close"]>c["open"] else None
            levels=["A"]
            if c["close"]>a["open"]: levels.append("B")
            if c["close"]>a["high"]: levels.append("C")
            for v in levels:
                variants.append(v+" alla")
                if color: variants.append(v+" "+color)
        if not variants: continue
        fs=["Ingen SMA"]
        for n in (20,50,200):
            if i+1>=n:
                sma=(sums[i+1]-sums[i+1-n])/n
                if c["close"]>sma: fs.append(f"SMA {n} över")
                elif c["close"]<sma: fs.append(f"SMA {n} under")
        for v in variants:
            for f in fs: signals[v,f][i]=(a["open"],a["close"],a["low"],b["low"])
    return signals

def inside_replay(bars, rr, minimum, maximum, risk, signals, entry_rule="Open1", stop_rule="Low1"):
    import math
    rows=[]; active=None; pending=None
    for i,z in enumerate(bars):
        if pending:
            e,sl,signal=pending; pending=None
            if z["low"]<=e:
                fill=min(e,z["open"])
                if fill>sl:
                    qty=math.floor(risk/(fill-sl))
                    if qty: active=dict(signal=signal,buy=z["date"],fill=fill,stop=sl,target=fill+rr*(fill-sl),qty=qty,status="open",limit=e)
        if active:
            t=active; first=t["buy"]==z["date"]; sl=t["stop"]; tp=t["target"]
            price=None
            if not first and z["open"]<=sl: price=z["open"]; status="SL"
            elif not first and z["open"]>=tp: price=z["open"]; status="TP"
            elif z["low"]<=sl: price=sl; status="SL"
            elif z["high"]>=tp and (not first or z["open"]<=t["limit"]): price=tp; status="TP"
            if price is not None:
                t.update(sell=z["date"],exit=price,status=status,pnl=(price-t["fill"])*t["qty"])
                rows.append(t); active=None
        if not active and i>=2 and minimum<=z["close"]<=maximum:
            s=signals.get(i)
            if s:
                o,c,l,l2=s
                e=o if entry_rule=="Open1" else (o+c)/2
                sl={"Close1":c,"Low1":l,"Low2":l2}[stop_rule]
                if e>sl: pending=(e,sl,z["date"])
    if active: rows.append(active)
    return rows

INSIDE_JOBS={}
INSIDE_LOCK=threading.Lock()
INSIDE_UNIVERSE_LOCK=threading.Lock()
INSIDE_UNIVERSE_CACHE=None

def inside_universe(job):
    global INSIDE_UNIVERSE_CACHE
    job["phase"]="Hämtar aktielista – externa datakällor kan ta flera minuter"
    with INSIDE_UNIVERSE_LOCK:
        if INSIDE_UNIVERSE_CACHE and time.monotonic()-INSIDE_UNIVERSE_CACHE[0]<900:
            return INSIDE_UNIVERSE_CACHE[1]
        result=universe("SE")
        INSIDE_UNIVERSE_CACHE=(time.monotonic(),result)
        return result
def inside_aggregate(rows):
    eq=peak=dd=0
    for p in rows.get("daily",()):
        eq+=p; peak=max(peak,eq); dd=max(dd,peak-eq)
    n=rows.get("closed",0); w=rows.get("wins",0); loss=rows.get("loss",0)
    return dict(closed=n,wins=w,losses=rows.get("losses",0),winPct=round(100*w/n,2) if n else None,net=round(eq,2),profitFactor=round(rows.get("gross",0)/loss,3) if loss else None,drawdown=round(dd,2),open=rows.get("open",0))

def inside_worker(job, mode, minimum, maximum, risk):
    try:
        items,note=inside_universe(job)
        items=list({x["symbol"]:x for x in items}.values())
        job.update(total=len(items),note=note,phase="Hämtar kurshistorik och testar")
        if not items: raise ValueError("Ingen aktielista")
        models={k:{} for k in lab_models()} if mode=="backtest" else {}
        from array import array
        from concurrent.futures import wait, FIRST_COMPLETED
        epoch=dt.date.today()-dt.timedelta(days=2200)
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending_items=iter(items)
            fs={}
            def submit_next():
                x=next(pending_items,None)
                if x is not None: fs[pool.submit(history,x,"SE","5y" if mode=="backtest" else "3mo")]=x
            for _ in range(3): submit_next()
            while fs:
                f=next(iter(wait(fs,return_when=FIRST_COMPLETED).done))
                x=fs.pop(f)
                submit_next()
                try:
                    bars=f.result(); job["covered"]+=1
                    if mode=="scan":
                        s=inside_signal(bars)
                        if s and minimum<=bars[-1]["close"]<=maximum:
                            e,sl=s
                            job["signals"].append(dict(ticker=x["ticker"],date=bars[-1]["date"],entry=round(e,4),stop=round(sl,4),target=round(e+2*(e-sl),4)))
                    else:
                        signals=inside_variants(bars)
                        for (v,f,rr,e,sl),rows in models.items():
                            if signals[v,f]:
                                for t in inside_replay(bars,rr,minimum,maximum,risk,signals[v,f],e,sl):
                                    if t["status"]=="open": rows["open"]=rows.get("open",0)+1; continue
                                    p=t["pnl"]; rows["closed"]=rows.get("closed",0)+1
                                    if p>0: rows["wins"]=rows.get("wins",0)+1; rows["gross"]=rows.get("gross",0)+p
                                    if p<0: rows["losses"]=rows.get("losses",0)+1; rows["loss"]=rows.get("loss",0)-p
                                    daily=rows.get("daily")
                                    if daily is None: daily=rows["daily"]=array("d",[0])*2202
                                    day=(dt.date.fromisoformat(t["sell"])-epoch).days
                                    if not 0<=day<len(daily): raise ValueError("Datum utanför historikintervallet")
                                    daily[day]+=p
                except Exception as exc: job["errors"].append(x["symbol"]+": "+str(exc)[:120])
                job["done"]+=1
        if not job["covered"]: raise ValueError("Ingen kursdata")
        if mode=="backtest": job["results"]=[dict(variant=v,filter=f,rr=r,entry=e,stop=sl,reference=(v=="KLAR KLICK" and f=="Ingen SMA" and r==2 and e=="Open1" and sl=="Close1"),**inside_aggregate(rows)) for (v,f,r,e,sl),rows in models.items()]
        job.update(status="complete",phase="Klart",completed_at=time.time())
    except Exception as exc: job.update(status="error",error=str(exc))

@app.post("/api/klar-inside")
def inside_start(mode:str="scan",minimum:float=5,maximum:float=1000000,risk:float=150):
    from fastapi import HTTPException
    if mode not in ("scan","backtest") or not 0<minimum<=maximum or not 0<risk<=100000: raise HTTPException(400,"Ogiltiga inställningar")
    with INSIDE_LOCK:
        for key,j in list(INSIDE_JOBS.items()):
            if j["status"]!="running" and time.time()-j.get("completed_at",0)>3600: INSIDE_JOBS.pop(key,None)
        for key,j in INSIDE_JOBS.items():
            if j["status"]=="running" and j.get("settings")!=[mode,minimum,maximum,risk]: raise HTTPException(409,"Ett annat KLAR INSIDE-jobb körs redan")
            if j.get("settings")==[mode,minimum,maximum,risk]:
                if j["status"]=="running": return {"id":key}
                if j["status"]=="complete" and not j["errors"] and time.time()-j.get("completed_at",0)<300: return {"id":key}
        key=uuid.uuid4().hex
        job=INSIDE_JOBS[key]=dict(status="running",phase="Startar",settings=[mode,minimum,maximum,risk],total=0,done=0,covered=0,errors=[],signals=[],results=[])
    threading.Thread(target=inside_worker,args=(job,mode,minimum,maximum,risk),daemon=True).start()
    return {"id":key}

@app.get("/api/klar-inside/{key}")
def inside_status(key:str):
    from fastapi import HTTPException
    if key not in INSIDE_JOBS: raise HTTPException(404,"Jobb saknas")
    return INSIDE_JOBS[key]

@app.get("/klar-inside",response_class=HTMLResponse)
def inside_page(): return Path(__file__).with_name("klar-inside.html").read_text(encoding="utf-8")
