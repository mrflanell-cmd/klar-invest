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

def history(item,market,period=None, *, use_cache=True):
    period=period or ("1y" if item.get("nova") or item.get("legend") else "3mo")
    zone=ZoneInfo("Europe/Stockholm" if market=="SE" else "America/New_York")
    now=dt.datetime.now(zone)
    # Refresh at the same daily-bar cutoff used by the original loader.
    cutoff=dt.time(18,15) if market=="SE" else dt.time(16,15)
    session=(str(now.date()),now.time()>=cutoff)
    loader = _history_cached if use_cache else _history_cached.__wrapped__
    return loader(item["symbol"],market,period,session)

@lru_cache(maxsize=128)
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
        volume = (quote.get("volume") or [None] * len(d.get("timestamp", [])))[ix]
        bars.append({"date":str(date),"open":o,"high":h,"low":l,"close":c,"volume":volume})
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

@app.get("/trend-retest-backtest", response_class=HTMLResponse)
def trend_retest_backtest_page():
    return Path(__file__).with_name("trend-retest-backtest.html").read_text(encoding="utf-8")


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


def history_4h(item):
    now = dt.datetime.now(TZ)
    # Refresh hourly; never reuse yesterday’s intraday data.
    return _history_4h_cached(item["symbol"], str(now.date()), now.hour)

@lru_cache(maxsize=4096)
def _history_4h_cached(symbol, date_key, hour_key):
    """Build completed Swedish 4H bars from Yahoo 60m data, anchored at 09:00 Stockholm."""
    item = {"symbol": symbol}
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(item["symbol"],safe="")
    r=requests.get(url,params={"range":"1mo","interval":"60m"},headers={"User-Agent":"Mozilla/5.0"},timeout=12)
    r.raise_for_status()
    result=r.json().get("chart",{}).get("result") or []
    if not result: raise ValueError("Inga 4H-kursdata")
    d=result[0]
    if d.get("meta",{}).get("currency")!="SEK": raise ValueError("Fel valuta")
    q=d["indicators"]["quote"][0]; zone=ZoneInfo("Europe/Stockholm"); groups={}
    for ix,t in enumerate(d.get("timestamp",[])):
        vals=[q[k][ix] for k in ("open","high","low","close")]
        if any(v is None for v in vals): continue
        stamp=dt.datetime.fromtimestamp(t,zone)
        # Swedish cash session: two complete 4H blocks, 09-13 and 13-17.
        if stamp.weekday()>=5 or stamp.time()<dt.time(9,0) or stamp.time()>=dt.time(17,0): continue
        start_hour=9 if stamp.hour<13 else 13
        key=(stamp.date(),start_hour)
        groups.setdefault(key,[]).append((stamp,*vals))
    bars=[]
    for (day,hour),rows in sorted(groups.items()):
        # Require four hourly observations so a partial block can never confirm.
        if len(rows)<4: continue
        rows=sorted(rows,key=lambda x:x[0])[:4]
        bars.append({"date":str(day)+" "+f"{hour:02d}:00","open":rows[0][1],
                     "high":max(x[2] for x in rows),"low":min(x[3] for x in rows),
                     "close":rows[-1][4]})
    return bars

def tom_4h_signal(bars):
    """KLAR mechanical Tom-inspired bullish 4H sweep/reclaim variant."""
    if len(bars)<2: return None
    first,sweep=bars[-2:]
    if not (sweep["low"] < first["low"] and sweep["close"] > first["high"]):
        return None
    entry=first["open"] if first["close"] < first["open"] else first["close"]
    stop=sweep["low"]
    if entry<=stop: return None
    return {"first":first,"sweep":sweep,"entry":entry,"stop":stop,
            "target_2r":entry+2*(entry-stop)}

def trend_retest_signal(bars):
    """Three declining daily closes, green reclaim of prior high, rising SMA50."""
    # Do not signal on an inactive latest bar. Use 60 positive-volume bars
    # to compute the two SMA50 values without future data.
    valid = [b for b in bars if (b.get("volume") or 0) > 0]
    if len(valid) < 60 or valid[-1]["date"] != bars[-1]["date"]:
        return None
    if len(bars) < 5 or any((b.get("volume") or 0) <= 0 for b in bars[-5:]):
        return None
    prev, d1, d2, d3, d4 = valid[-5:]
    sma50 = sum(b["close"] for b in valid[-50:]) / 50
    sma_prev = sum(b["close"] for b in valid[-60:-10]) / 50
    if not (prev["close"] > d1["close"] > d2["close"] > d3["close"]
            and d4["close"] > max(d4["open"], d3["high"], sma50)
            and sma50 > sma_prev):
        return None
    entry = d4["close"]
    stop = min(d1["low"], d2["low"], d3["low"])
    if not 0 < stop < entry:
        return None
    # Anchor shape uses entry/stop rather than the first candle's body.
    return {"open":entry, "close":stop}, d4


def unified_patterns(bars):
    """Daily scanner signals, using only completed OHLC bars."""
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
        # Tre gröna: L1 green, L2 gap under L1 open and close within L1 body,
        # L3 green and closes above L1 close. Identical to the research rule.
        first, second, third = bars[-3:]
        if (first["close"] > first["open"]
                and second["open"] < first["open"] < second["close"] <= first["close"]
                and third["close"] > max(third["open"], first["close"])):
            out.append(("klar_tre_grona", first, third))
        # Two independently labelled red–red–green gap patterns.
        if (first["close"] < first["open"]
                and second["close"] < second["open"]
                and second["open"] > first["open"]
                and third["close"] > third["open"]):
            if first["close"] <= second["close"] <= first["open"] and third["close"] > first["open"]:
                out.append(("klar_rrg_inuti", first, third))
            if second["close"] > first["open"] and third["close"] > second["close"]:
                out.append(("klar_rrg_over", first, third))
    if len(bars) >= 4:
        red, green, confirmation, fourth = bars[-4:]
        if (valid_pair(red, green)
                and confirmation["close"] > max(confirmation["open"], red["open"])
                and red["close"] < fourth["close"] < fourth["open"]
                and 7 <= red["open"] <= 1000):
            out.append(("klar_fyra", red, fourth))
    trend = trend_retest_signal(bars)
    if trend is not None:
        out.append(("trend_retest", *trend))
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
        session_dates = set()
        trend_candidates = []
        def check(item):
            try:
                try:
                    bars = history(item, "SE", "6mo")
                except Exception:
                    # Preserve existing short-pattern coverage if the longer
                    # history request fails. Trend & Retest needs 60 sessions.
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
                session_dates.update(b["date"] for b in bars[-5:])
                if len([b for b in bars if (b.get("volume") or 0) > 0]) >= 60:
                    job["trend_eligible"] = job.get("trend_eligible", 0) + 1
                last=bars[-1]
                original_in_range = options.min_price <= last["close"] <= options.max_price
                if original_in_range:
                    job["in_range"] += 1
                for method, red, signal in unified_patterns(bars):
                    # Fyra uses the backtest's exact buy-price range in unified_patterns.
                    if method not in ("klar_fyra", "trend_retest") and not original_in_range:
                        continue
                    entry, stop = ((red["close"], red["open"]) if method == "klar_tre_grona"
                                   else (red["open"], red["close"]))
                    if entry <= stop:
                        continue
                    confirmed = method != "two_candles"
                    result = {
                        "ticker":item["ticker"],"name":item["name"],
                        "symbol":item["symbol"],"exchange":item.get("exchange"),
                        "date":last["date"],"pattern":method,
                        "confirmed":confirmed,
                        "status":("FYRA – LIMIT NÄSTA BÖRSDAG" if method == "klar_fyra" else
                                  "TRE GRÖNA – BEKRÄFTAD" if method == "klar_tre_grona" else
                                  "RRG GAP INUTI – BEKRÄFTAD" if method == "klar_rrg_inuti" else
                                  "RRG GAP ÖVER – BEKRÄFTAD" if method == "klar_rrg_over" else
                                  "TREND & RETEST – LIMIT NÄSTA BÖRSDAG" if method == "trend_retest" else
                                  "BEKRÄFTAD" if confirmed else "TVÅ LJUS – INVÄNTAR BEKRÄFTELSE"),
                        "entry":round(entry,4),"stop":round(stop,4),
                        "target_2r":round(entry+2*(entry-stop),4),
                        "close":round(last["close"],4)
                    }
                    if method == "trend_retest":
                        trend_candidates.append((result, tuple(b["date"] for b in bars[-5:])))
                    else:
                        job["results"].append(result)
        # Publish new-pattern candidates only after all available dates have
        # been compared. A stale/suspended symbol must not become tomorrow's
        # new signal, and the five pattern dates must be consecutive sessions.
        latest_dates = tuple(sorted(session_dates)[-5:])
        if job.get("state") != "stopped" and len(latest_dates) == 5:
            job["results"].extend(result for result, dates in trend_candidates if dates == latest_dates)
            job["warnings"].append("Trend & Retest: signalerna kontrollerade mot de fem senaste marknadsdatumen i hämtade kursserier ("+latest_dates[-1]+").")
        job["results"].sort(key=lambda x:(x["pattern"],x["ticker"]))
        if job.get("state") != "stopped":
            job["state"]="done"
            job["stage"]="Scanning färdig"
            job["warnings"].append("Trend & Retest: " + str(job.get("trend_eligible", 0)) +
                                   " aktier med minst 60 dagsljus med positiv volym.")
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
    if not re.fullmatch(r"[A-Za-z0-9.^=\-]{1,32}", symbol) or interval not in ("5m","10m","15m","30m","60m","4h","1d","1wk","1mo"):
        raise HTTPException(400, "Ogiltig symbol eller tidsram")
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(symbol.upper(),safe=""), params={"range":"5d" if interval in ("5m","10m","15m","30m") else "1mo" if interval in ("60m","4h") else "1y" if interval=="1d" else "5y","interval":"5m" if interval=="10m" else "60m" if interval=="4h" else interval},headers={"User-Agent":"Mozilla/5.0"},timeout=15)
        r.raise_for_status()
        d=r.json()["chart"]["result"][0]
        q=d["indicators"]["quote"][0]
        bars=[]
        for i,t in enumerate(d["timestamp"]):
            o,h,l,c=[q[k][i] for k in ("open","high","low","close")]
            if any(v is None for v in (o,h,l,c)):continue
            bars.append({"time":t,"open":o,"high":h,"low":l,"close":c,"volume":q.get("volume",[None]*len(d["timestamp"]))[i]})
        if interval=="4h":
            zone=ZoneInfo("Europe/Stockholm"); grouped={}
            for b in bars:
                stamp=dt.datetime.fromtimestamp(b["time"],zone)
                if stamp.weekday()>=5 or stamp.time()<dt.time(9,0) or stamp.time()>=dt.time(17,0): continue
                start_hour=9 if stamp.hour<13 else 13
                key=(stamp.date(),start_hour)
                grouped.setdefault(key,[]).append(b)
            built=[]
            for (day,hour),rows in sorted(grouped.items()):
                if len(rows)<4: continue
                rows=sorted(rows,key=lambda x:x["time"])[:4]
                built.append({"time":int(dt.datetime.combine(day,dt.time(hour),tzinfo=zone).timestamp()),
                    "open":rows[0]["open"],"high":max(x["high"] for x in rows),
                    "low":min(x["low"] for x in rows),"close":rows[-1]["close"],
                    "volume":sum((x.get("volume") or 0) for x in rows)})
            bars=built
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



from klar_target import target_study
TARGET_JOBS={}
TARGET_CHECKPOINT=Path('/tmp/klar-target-ljus-v4.json')
def target_save(key,job):
    import json
    tmp=TARGET_CHECKPOINT.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-8') as out:
        json.dump({'id':key,'job':job},out,default=str,separators=(',',':'))
    tmp.replace(TARGET_CHECKPOINT)

def target_worker(job):
    try:
        items=[]; notes=[]
        for market in ("SE",):
            try:
                batch,note=universe(market)
                batch=[x for x in batch if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
                items.extend((market,x) for x in {x["symbol"]:x for x in batch}.values())
                notes.append(market+": "+note)
            except Exception as exc:job["errors"].append(market+": "+str(exc)[:150])
        job.update(total=len(items),note=" | ".join(notes))
        aggregate={}; signals=[]; per_stock={}
        def one(pair):
            market,item=pair
            return target_study(history(item,market,"5y"),minimum=8 if market=="SE" else 5,maximum=250 if market=="SE" else 20)
        import sqlite3, json
        key=next(k for k,v in TARGET_JOBS.items() if v is job)
        db=sqlite3.connect('/tmp/target-'+key+'.sqlite')
        db.execute('create table stats (rule text, symbol text, split integer, data text)')
        db.execute('create index rule_idx on stats(rule)')
        for market,item in items:
            try:
                stats,found=one((market,item))
                signals.extend(dict(x,symbol=item["symbol"],market=market) for x in found)
                for k,v in stats.items():
                    a=aggregate.setdefault((market,*k),[0]*22)
                    for j in range(22):a[j]+=v[j]
                db.executemany('insert into stats values (?,?,?,?)',((name,item["symbol"],split,json.dumps(v)) for (name,split),v in stats.items()))
                db.commit()
            except Exception as exc:job["errors"].append(market+" "+item["symbol"]+": "+str(exc)[:100])
            finally:
                _history_cached.cache_clear()
            job["done"]+=1
        rows=[]
        for name in {name for market,name,split in aggregate}:
            v=aggregate.get(("SE",name,0),[0]*22)
            w=aggregate.get(("SE",name,1),[0]*22)
            def metrics(z):
                n=z[0]
                return dict(n=n,hit=z[1]/n if n else None,first=z[5]/n if n else None,first_up=z[7]/n if n else None,first_down=z[6]/n if n else None,above=z[2],below=n-z[2],mean_days=z[9]/z[1] if z[1] else None, baseline_r=z[10], filtered_baseline_r=z[13], target_r=z[12], improvement_r=z[12]-z[10], target_wins=z[14], above_2r=z[15], wins_above_2r=z[16], below_stop=z[18], below_baseline_wins=z[20], peak_r=z[21]/n if n else None)
            per_stock={}
            for symbol,split,data in db.execute("select symbol,split,data from stats where rule=?",(name,)):
                per_stock.setdefault(symbol,{})[(name,split)]=json.loads(data)
            stocks=[dict(symbol=s,SE=metrics(z.get((name,0),[0]*22)),validation=metrics(z.get((name,1),[0]*22))) for s,z in per_stock.items()]
            eligible=[s for s in stocks if s["SE"]["n"]>=10 and s["validation"]["n"]>=5]
            better=sum(s["SE"]["improvement_r"]>0 and s["validation"]["improvement_r"]>0 for s in eligible)
            rows.append(dict(rule=name,SE=metrics(v),validation=metrics(w),stocks=[[s["symbol"],s["SE"]["n"],round(s["SE"]["improvement_r"],3),round(s["validation"]["improvement_r"],3),s["SE"]["hit"],s["SE"]["first"],s["validation"]["n"]] for s in stocks],eligible_stocks=len(eligible),better_stocks=better))
        rows.sort(key=lambda x:(x["SE"]["n"]>=30,x["better_stocks"],x["SE"]["improvement_r"]),reverse=True)
        db.close()
        Path("/tmp/target-"+key+".sqlite").unlink(missing_ok=True)
        finished=dict(job,status="complete",rows=rows,signals=signals)
        target_save(key,finished)
        job.update(status="complete")
    except Exception as exc:job.update(status="error",error=str(exc))
@app.post("/api/klar-target")
def target_start():
    from fastapi import HTTPException
    for key,j in TARGET_JOBS.items():
        if j["status"]=="running":return {"id":key}
    if len(TARGET_JOBS)>=3:TARGET_JOBS.pop(next(iter(TARGET_JOBS)))
    key=uuid.uuid4().hex
    job=TARGET_JOBS[key]=dict(status="running",total=0,done=0,errors=[],rows=[],signals=[])
    threading.Thread(target=target_worker,args=(job,),daemon=True).start()
    return {"id":key}
@app.get("/api/klar-target/{key}")
def target_result(key:str):
    from fastapi import HTTPException
    if key not in TARGET_JOBS and TARGET_CHECKPOINT.exists():
        import json
        saved=json.loads(TARGET_CHECKPOINT.read_text(encoding="utf-8"))
        if saved["id"]==key:TARGET_JOBS[key]=saved["job"]
    if key not in TARGET_JOBS:raise HTTPException(404,"Test saknas")
    from fastapi.responses import FileResponse
    job=TARGET_JOBS[key]
    if job["status"]=="complete" and TARGET_CHECKPOINT.exists():
        return FileResponse(TARGET_CHECKPOINT,media_type="application/json")
    return job
@app.get("/klar-target",response_class=HTMLResponse)
def target_page():
    return Path(__file__).with_name("klar-target.html").read_text(encoding="utf-8")


# TOM 4H historical backtest — separate from the live scanner.
TOM_BT_JOBS={}
def tom_history_4h(item, period="730d"):
    url="https://query1.finance.yahoo.com/v8/finance/chart/"+requests.utils.quote(item["symbol"],safe="")
    r=requests.get(url,params={"range":period,"interval":"60m","includePrePost":"false"},
                   headers={"User-Agent":"Mozilla/5.0"},timeout=18)
    r.raise_for_status(); result=r.json().get("chart",{}).get("result") or []
    if not result: raise ValueError("Ingen timhistorik")
    d=result[0]; q=d["indicators"]["quote"][0]; zone=ZoneInfo("Europe/Stockholm"); groups={}
    for i,t in enumerate(d.get("timestamp",[])):
        vals=[q[k][i] for k in ("open","high","low","close")]
        if any(v is None for v in vals): continue
        stamp=dt.datetime.fromtimestamp(t,zone)
        if stamp.weekday()>=5 or stamp.time()<dt.time(9) or stamp.time()>=dt.time(17): continue
        hour=9 if stamp.hour<13 else 13
        groups.setdefault((stamp.date(),hour),[]).append((stamp,*vals))
    bars=[]
    for (day,hour),rows in sorted(groups.items()):
        if len(rows)<4: continue
        rows=sorted(rows,key=lambda x:x[0])[:4]
        bars.append({"date":f"{day} {hour:02d}:00","open":rows[0][1],
          "high":max(x[2] for x in rows),"low":min(x[3] for x in rows),"close":rows[-1][4]})
    return bars

def tom_backtest_one(item):
    bars=tom_history_4h(item); trades=[]; signals=0; filled=0; unfilled=0
    for i in range(1,len(bars)-1):
        a,b=bars[i-1],bars[i]
        if not (b["low"]<a["low"] and b["close"]>a["high"]): continue
        entry=a["open"] if a["close"]<a["open"] else a["close"]
        stop=b["low"]; risk=entry-stop
        if risk<=0: continue
        signals+=1
        signal_day=dt.date.fromisoformat(b["date"][:10])
        # User's real execution rule: confirmation must be finished first.
        # The limit order is NOT active later on signal day; earliest fill is next trading day.
        fill=None
        for j in range(i+1,len(bars)):
            x=bars[j]; day=dt.date.fromisoformat(x["date"][:10])
            if day<=signal_day: continue
            trading_days=len({dt.date.fromisoformat(z["date"][:10]) for z in bars[i+1:j+1]
                              if dt.date.fromisoformat(z["date"][:10])>signal_day})
            if trading_days>5: break
            # Buy-limit at entry: if market gaps below the limit, model fill at the better opening price.
            if x["low"]<=entry:
                fill=j; fill_price=min(entry,x["open"]); break
        if fill is None:
            unfilled+=1; continue
        filled+=1
        actual_risk=fill_price-stop
        if actual_risk<=0: continue
        for rr in (1,1.5,2,2.5,3,4,5):
            # TP/SL are based on the planned setup risk, matching the order plan.
            tp=entry+rr*risk; outcome=None; exit_i=None; mae=0; mfe=0
            for j in range(fill,len(bars)):
                x=bars[j]; mae=min(mae,(x["low"]-fill_price)/actual_risk); mfe=max(mfe,(x["high"]-fill_price)/actual_risk)
                hit_sl=x["low"]<=stop; hit_tp=x["high"]>=tp
                if hit_sl and hit_tp:
                    outcome="AMBIG"; exit_i=j; break
                if hit_sl: outcome="SL"; exit_i=j; break
                if hit_tp: outcome="TP"; exit_i=j; break
                if j-fill>=40: outcome="TIME"; exit_i=j; break
            trades.append({"symbol":item["symbol"],"signal":b["date"],"first_color":"red" if a["close"]<a["open"] else "green",
              "entry":round(entry,4),"fill_price":round(fill_price,4),"stop":round(stop,4),"rr":rr,"outcome":outcome,
              "bars_to_exit":None if exit_i is None else exit_i-fill,"mae_r":round(mae,3),"mfe_r":round(mfe,3),
              "risk_pct":round(100*risk/entry,2)})
    return trades,signals,filled,unfilled

def tom_bt_worker(job):
    try:
        items,note=universe("SE"); items=[x for x in items if x.get("exchange") in ("OMXSTO","FIRST_NORTH")]
        job.update(total=len(items),note=note)
        alltr=[]; total_signals=total_filled=total_unfilled=0
        with ThreadPoolExecutor(max_workers=4) as pool:
            fut={pool.submit(tom_backtest_one,x):x for x in items}
            for f in as_completed(fut):
                try:
                    tr,sg,fi,uf=f.result(); alltr.extend(tr); total_signals+=sg; total_filled+=fi; total_unfilled+=uf
                except Exception as exc: job["errors"].append(fut[f]["ticker"]+": "+str(exc)[:120])
                job["done"]+=1
        rows=[]
        for rr in (1,1.5,2,2.5,3,4,5):
            t=[x for x in alltr if x["rr"]==rr]; resolved=[x for x in t if x["outcome"] in ("TP","SL")]
            wins=sum(x["outcome"]=="TP" for x in resolved); losses=len(resolved)-wins
            net=wins*rr-losses; grosswin=wins*rr
            pf=(grosswin/losses) if losses else None
            rows.append({"rr":rr,"trades":len(t),"resolved":len(resolved),"wins":wins,"losses":losses,
              "ambiguous":sum(x["outcome"]=="AMBIG" for x in t),"timeout":sum(x["outcome"]=="TIME" for x in t),
              "winrate":round(100*wins/len(resolved),2) if resolved else None,
              "net_r":round(net,2),"avg_r":round(net/len(resolved),3) if resolved else None,
              "profit_factor":round(pf,3) if pf is not None else None,
              "avg_mfe_r":round(sum(x["mfe_r"] for x in t)/len(t),3) if t else None,
              "avg_mae_r":round(sum(x["mae_r"] for x in t)/len(t),3) if t else None})
        job.update(status="complete",rows=rows,trades=alltr,signals_count=total_signals,filled_count=total_filled,unfilled_count=total_unfilled,fill_rate=round(100*total_filled/total_signals,2) if total_signals else None)
    except Exception as exc: job.update(status="error",error=str(exc))

@app.post("/api/tom-4h-backtest")
def tom_bt_start():
    if any(x["status"]=="running" for x in TOM_BT_JOBS.values()):
        return {"id":next(k for k,v in TOM_BT_JOBS.items() if v["status"]=="running")}
    key=uuid.uuid4().hex; job=TOM_BT_JOBS[key]=dict(status="running",total=0,done=0,errors=[],rows=[],trades=[])
    threading.Thread(target=tom_bt_worker,args=(job,),daemon=True).start(); return {"id":key}

@app.get("/api/tom-4h-backtest/{key}")
def tom_bt_result(key:str):
    from fastapi import HTTPException
    if key not in TOM_BT_JOBS: raise HTTPException(404,"Backtest saknas")
    return TOM_BT_JOBS[key]

@app.get("/tom-4h-backtest",response_class=HTMLResponse)
def tom_bt_page():
    return Path(__file__).with_name("tom-4h-backtest.html").read_text(encoding="utf-8")

# Independent research page; production screening unchanged.
from tom_research import install as install_tom_research
install_tom_research(app, universe)

from klar_entry import install as install_klar_entry
install_klar_entry(app, universe, history)

from klar_buyday import install as install_klar_buyday
install_klar_buyday(app, universe, history)
from klar_abc import install as install_klar_abc
install_klar_abc(app, universe, history)
from klar_abc_v2 import install as install_klar_abc_v2
install_klar_abc_v2(app, universe, history)
from klar_abc_v3 import install as install_klar_abc_v3
install_klar_abc_v3(app, universe, history)
from klar_abc_stopptest import install as install_klar_abc_stopptest
install_klar_abc_stopptest(app, universe, history)
from klar_harami import install as install_klar_harami
install_klar_harami(app, universe, history)
from klar_hammaren import install as install_klar_hammaren
install_klar_hammaren(app, universe, history)
from klar_ema20 import install as install_klar_ema20
install_klar_ema20(app, universe, history)
from klar_utbrott20 import install as install_klar_utbrott20
install_klar_utbrott20(app, universe, history)

from klar_flow import install as install_klar_flow
install_klar_flow(app, universe, history)

from klar_bottom import install as install_klar_bottom
install_klar_bottom(app, universe, history)


@app.get("/klar-green-price", response_class=HTMLResponse)
def klar_green_price_page():
    return Path(__file__).with_name("klar-green-price.html").read_text(encoding="utf-8")


@app.get("/api/klar-green-price")
def klar_green_price_results():
    return FileResponse(Path(__file__).with_name("klar-green-price-results.json"),
                        media_type="application/json")


# Isolated daily RGG optimization lab.
from klar_rgg_lab import install as install_klar_rgg_lab
install_klar_rgg_lab(app, universe, history)

# Separate RGG High 2.0 research engine; existing strategies unchanged.
from klar_rgg_high2 import install as install_rgg_high2
install_rgg_high2(app, universe, history)

# COLOR LAB is independent of every existing strategy.
from klar_color_lab import install as install_color_lab
install_color_lab(app, history)


# Standalone historical comparison; no scanner or execution changes.
@app.get("/klar-dip-flip-lab", response_class=HTMLResponse)
def klar_dip_flip_lab():
    return Path(__file__).with_name("klar-dip-flip-lab.html").read_text(encoding="utf-8")

@app.get("/api/klar-dip-flip-lab")
def klar_dip_flip_results():
    return FileResponse(Path(__file__).with_name("klar-dip-flip-results.json"),
                        media_type="application/json")


# Isolated entry/SL comparison, no scanner modifications.
from klar_rgg_entry import install as install_rgg_entry
install_rgg_entry(app, history)

# Isolated frozen mathematical L4 forecast study; no existing strategy changes.
from klar_math_lab import install as install_klar_math_lab
install_klar_math_lab(app)

# Independent Candle DNA Golden Formula research; no existing strategy changes.
from klar_golden_formula import install as install_golden_formula
install_golden_formula(app, history)
from klar_sl_recovery import install_recovery
install_recovery(app, history)

from klar_7550 import install as install_7550
install_7550(app, history)

from klar_edge_live import install as install_edge_live
install_edge_live(app, universe, history)
