import json, random, requests, concurrent.futures, pathlib, sys, time
universe=pathlib.Path(__file__).with_name('klar-color-universe.json')
if not universe.exists():universe=pathlib.Path(__file__).with_name('universe.json')
symbols=json.load(open(universe))
random.Random(1729).shuffle(symbols)
n=int(sys.argv[1]) if len(sys.argv)>1 else len(symbols)
p=pathlib.Path('ohlc'); p.mkdir(exist_ok=True)
def fetch(s):
 f=p/(s+'.json')
 if f.exists():return s,'cached'
 try:
  r=requests.get('https://query2.finance.yahoo.com/v8/finance/chart/'+s,params={'range':'5y','interval':'1d'},headers={'User-Agent':'Mozilla/5.0'},timeout=24)
  r.raise_for_status()
  d=r.json()['chart']['result'][0]
  if d['meta']['currency']!='SEK':return s,'currency'
  tmp=f.with_suffix('.tmp');tmp.write_text(json.dumps(d,separators=(',',':')));tmp.replace(f)
  return s,len(d['timestamp'])
 except Exception as e:return s,str(e)[:160]
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex,open('fetch-status.tsv','a',buffering=1) as log:
 for i,(s,v) in enumerate(ex.map(fetch,symbols[:n]),1):
  print(s,v,sep='\t',file=log)
  if i%10==0:print(i,n,s,v,flush=True)
