"""Reproduce the published comparison from a Yahoo daily OHLC/dividends JSONL snapshot."""
import bisect
import json
import math
import sys
from pathlib import Path

EPS = 1e-5
FIRST, LAST = "2022-01-01", "2026-11-30"
ENTRIES = ("red", "close", "wick", "confirm_low", "confirm_open")
VARIANTS = tuple(k+s for s in ("", "_l2sl") for k in ENTRIES)
FEES = (0, .25, .35)


def buy_and_exit(bars, dividends, day, limit, stop, optimistic=False):
    """Return one simulated round trip, or an open mark at the data cutoff."""
    date, opening, high, low, close = bars[day]
    if limit <= stop + EPS or low > limit + EPS:
        return None
    qty = min(math.floor(2500 / limit + EPS), math.floor(150 / (limit-stop) + EPS))
    if qty < 1:
        return None
    fill = min(limit, opening)
    # Anchor 2R to the planned limit (TradingView drawing); opening improvement
    # affects the actual simulated gain/loss, but not the resting target.
    target = round(limit + 2*(limit-stop), 5)
    unclear = opening > limit + EPS and high >= target - EPS and close < target - EPS
    cash_div = 0
    pending_stop = False
    for j in range(day, len(bars)):
        date, opening, high, low, close = bars[j]
        if j > day:
            cash_div += dividends.get(date, 0)
        if pending_stop:
            return qty, fill, opening, cash_div, "closed", unclear
        if high >= target - EPS and (j != day or not unclear or optimistic):
            return qty, fill, max(target, opening) if j > day else target, cash_div, "closed", unclear
        pending_stop = close < stop - EPS
    return qty, fill, close, cash_div, "open", unclear


def compare(path):
    raw = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    usable = [(symbol, [(d, *map(lambda p: round(p, 5), prices)) for d, *prices in b], div or {})
              for symbol, b, div, *_ in raw if b]
    calendar = sorted({b[0] for _, bars, _ in usable for b in bars})
    signal_rows = []
    missing = 0
    invalid_counts = {k:0 for k in VARIANTS}
    for symbol, bars, div in usable:
        for i in range(2, len(bars)):
            _, o1, _, _, c1 = bars[i-2]
            _, o2, h2, l2, c2 = bars[i-1]
            date, o3, _, l3, c3 = bars[i]
            if not (FIRST <= date <= LAST and 7 <= o1 <= 1000 and c1 < o1-EPS
                    and o2 < c1-EPS and c1+EPS < c2 <= o1+EPS
                    and c3 > max(o3, o1)+EPS):
                continue
            j = bisect.bisect_right(calendar, date)
            if i+1 >= len(bars) or j >= len(calendar) or bars[i+1][0] != calendar[j]:
                missing += 1
                continue
            results = {}
            for suffix, stop in (("", c1), ("_l2sl", l2)):
                for entry, limit in zip(ENTRIES, (o1, c2, h2, l3, o3)):
                    key = entry + suffix
                    invalid_counts[key] += int(limit <= stop + EPS)
                    results[key] = [buy_and_exit(bars, div, i+1, limit, stop, optimistic)
                                    for optimistic in (False, True)]
            signal_rows.append((date, results))
    periods = {"all": signal_rows, **{str(y):[r for r in signal_rows if r[0].startswith(str(y))]
                                      for y in range(2022, 2027)},
               "nov": [r for r in signal_rows if r[0].startswith("2026-11")]}
    def summary(trades, fee):
        filled = [t for t in trades if t is not None]
        closed = [t for t in filled if t[4] == "closed"]
        rate = fee/100
        vals = [(out-paid+dv)*q - (max(1, q*paid*rate)+max(1,q*out*rate) if rate else 0)
                for q, paid, out, dv, _, _ in closed]
        wins = [v for v in vals if v > EPS]
        losses = [v for v in vals if v < -EPS]
        return dict(filled=len(filled), closed=len(closed), open=len(filled)-len(closed),
                    ambiguous=sum(t[5] for t in filled), net=round(sum(vals),2),
                    wins=len(wins), losses=len(losses),
                    avgWin=round(sum(wins)/len(wins),2) if wins else None,
                    avgLoss=round(sum(losses)/len(losses),2) if losses else None)
    return dict(first=FIRST,last=LAST,dataThrough=calendar[-1],universe=len(raw),
                usable=len(usable),missing=missing,invalid_counts=invalid_counts,periods={
        p:dict(signals=len(rows),results={
            str(fee):{k:[summary([r[1][k][e] for r in rows],fee)
                         for e in (0,1)] for k in VARIANTS}
            for fee in FEES}) for p, rows in periods.items()})


if __name__ == "__main__":
    print(json.dumps(compare(sys.argv[1]), separators=(",", ":"), allow_nan=False))


