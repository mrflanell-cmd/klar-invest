import unittest
from klar_rgg_lab import *

def sample(open_after=102, low_after=99, close_after=103):
    return dict(symbol='TEST.ST',exchange='OMXSTO',date='2024-01-01',period='dev',a=[100,101,95,96],b=[94,99,93,98],c=[97,104,96,103],atr=2,filters=[0],future=[['2024-01-02',open_after,110,low_after,close_after]]+[[f'2024-01-{i:02d}',103,109,102,107] for i in range(3,30)])

class Lab(unittest.TestCase):
    def test_fill_and_no_same_day_tp(self):
        t=simulate(sample(),BASE,0,0)
        self.assertTrue(t['filled']);self.assertEqual(t['entry_date'],'2024-01-02');self.assertEqual(t['end'],'2024-01-03');self.assertEqual(t['fill'],100);self.assertEqual(t['target'],108)
        self.assertEqual(t['qty'],30);self.assertEqual(t['pnl'],238)
    def test_limit_no_touch(self):
        t=simulate(sample(low_after=100),BASE,0,0);self.assertFalse(t['filled'])
    def test_gap_is_not_erased(self):
        r=sample(open_after=90,low_after=88,close_after=91);r['future'][1][1]=85
        t=simulate(r,BASE,0,0);self.assertTrue(t['gap']);self.assertEqual(t['exit'],85);self.assertLess(t['pnl'],0)
    def test_cash_and_slots(self):
        rr=[dict(sample(),symbol=f'T{i}.ST') for i in range(12)]
        m=portfolio(rr,BASE,0,0,0);self.assertEqual(m['n'],6);self.assertEqual(m['skipped'],6)
    def test_dip_close_exit_and_fee(self):
        r=sample(open_after=96,low_after=95,close_after=110)
        t=simulate(r,DIP,.0025,0); self.assertEqual(t['entry_date'],'2024-01-02');self.assertEqual(t['end'],'2024-01-03');self.assertEqual(t['exit'],103);self.assertAlmostEqual(t['stop'],93.12)
    def test_signals_and_volume(self):
        import datetime as dt
        base=dt.date(2023,1,1); bars=[dict(date=str(base+dt.timedelta(days=i)),open=100,high=102,low=98,close=100,volume=100_000) for i in range(260)]
        for j,vals in enumerate(([100,101,95,96],[94,99,93,98],[97,104,96,103])):
            bars[200+j].update(dict(zip(('open','high','low','close'),vals)))
        bars[202]['volume']=200000
        rr=signals(bars,'TEST','OMXSTO');self.assertEqual(len(rr),1);self.assertIn(28,rr[0]['filters']); self.assertEqual(rr[0]['date'],bars[202]['date']);self.assertEqual(rr[0]['future'][0][0],bars[203]['date'])
    def test_research(self):
        dev=[dict(sample(),symbol=f'T{i}.ST') for i in range(36)]
        test=[dict(sample(),symbol=f'T{i}.ST',period='test') for i in range(36)]
        result=research(dev+test,0,0);self.assertGreaterEqual(result['variants'],2268);self.assertEqual(result['results'][0]['name'],'Original KLAR KLICK');self.assertEqual(result['results'][0]['test']['n'],6)
if __name__=='__main__':unittest.main()
