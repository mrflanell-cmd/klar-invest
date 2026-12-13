import unittest
from datetime import date,timedelta
from klar_hammaren import study,summary


def fixture():
    begin=date(2025,2,1)
    bars=[dict(open=281,high=283,low=279,close=282,date=str(begin+timedelta(days=i))) for i in range(26)]
    for i,close in enumerate((290,287,282)):
        bars[i].update(open=close+1,high=close+2,low=close-1,close=close)
    bars[3].update(open=279,high=280.4,low=275.8,close=280)
    bars[4].update(open=280,high=282,low=279,close=280.5)
    bars[5].update(open=281,high=292,low=280,close=286)
    return bars


class Contract(unittest.TestCase):
    def test_confirm_then_entry_day_target(self):
        row,=study(fixture())
        self.assertEqual((row["fill"],row["stop"],row["shares"]),(281,275.8,8))
        self.assertAlmostEqual(row["target"],291.4)
        self.assertGreater(row["order_date"],row["date"])
        self.assertFalse(row["ambiguous"])
        self.assertEqual(row["strict"]["hit"]["date"],row["order_date"])
        self.assertEqual(row["strict"]["hit"],row["strict"]["nohit"])
        self.assertAlmostEqual(summary([row],0)[0]["net_low"],83.2)

    def test_strict_confirmation_no_lookahead_and_decline(self):
        b=fixture(); b[4]["close"]=280.4
        self.assertEqual(study(b),[])
        b=fixture(); b[1]["close"]=291
        self.assertEqual(study(b),[])
        b=fixture(); b[4]["close"]=280.39; b[5]["close"]=300
        self.assertEqual(study(b),[])

    def test_gap_skip_and_strict_stop_exit_next_open(self):
        b=fixture(); b[5].update(open=275.8,low=275.1)
        self.assertEqual(study(b)[0]["status"],"gap_skipped")
        b=fixture(); b[5].update(high=282,low=275.8,close=275.8)
        b[6].update(open=276,high=280,low=275,close=275.79)
        b[7].update(open=274,low=273)
        row,=study(b)
        self.assertEqual(row["strict"]["hit"]["date"],b[7]["date"])
        self.assertEqual(row["strict"]["hit"]["price"],274)
        self.assertEqual(row["strict"]["hit"]["reason"],"SL nästa öppning")
