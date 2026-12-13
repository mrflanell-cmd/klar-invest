import unittest
from datetime import date,timedelta
from klar_harami import study,summary


def fixture():
    begin=date(2025,2,1)
    bars=[dict(open=100,high=103,low=96,close=99,date=str(begin+timedelta(days=i))) for i in range(24)]
    bars[0].update(open=100,high=102,low=89,close=90)
    bars[1].update(open=93,high=103,low=88,close=97)
    bars[2].update(open=99,high=105,low=98,close=101)
    bars[3].update(open=103,high=114,low=92,close=93)
    bars[4].update(open=91,high=96,low=90,close=92)
    bars[5].update(open=90,high=95,low=89,close=94)
    return bars


class Contract(unittest.TestCase):
    def test_exact_rules_without_wick_containment(self):
        row,=study(fixture())
        self.assertEqual((row["limit"],row["stop"],row["target"],row["shares"]),(100,93,114,25))
        self.assertFalse(row["l2_wicks_inside"])
        self.assertTrue(row["ambiguous"])
        self.assertEqual(row["strict"]["hit"]["price"],114)
        self.assertEqual(row["strict"]["nohit"]["price"],90)
        result=summary([row],.0025)
        self.assertAlmostEqual(result[0]["net_low"],25*(-10-.0025*190))
        self.assertAlmostEqual(result[0]["net_high"],25*(14-.0025*214))
        self.assertEqual(result[1]["label"],"2025")

    def test_reject_body_touch_and_unconfirmed_third(self):
        for i,k,v in ((1,"open",90),(1,"close",100),(1,"close",92),(2,"close",100),(2,"open",102)):
            b=fixture(); b[i][k]=v
            self.assertEqual(study(b),[])

    def test_gap_and_next_day_limit_only(self):
        b=fixture(); b[3].update(open=93)
        self.assertEqual(study(b)[0]["status"],"gap_skipped")
        b=fixture(); b[3].update(low=101,close=105)
        self.assertEqual(study(b)[0]["status"],"untouched")

    def test_open_fill_and_equality_stop(self):
        b=fixture(); b[3].update(open=99,high=110)
        row,=study(b)
        self.assertEqual(row["fill"],99)
        self.assertFalse(row["ambiguous"])
        self.assertEqual(row["strict"]["hit"]["date"],b[5]["date"])

    def test_fill_day_close_above_target_proves_post_fill_touch(self):
        for close in (114,115):
            b=fixture()
            b[3].update(open=103,high=116,low=99,close=close)
            row,=study(b)
            self.assertEqual((row["fill"],row["stop"],row["target"]),(100,93,114))
            self.assertFalse(row["ambiguous"])
            self.assertEqual(row["strict"]["hit"],row["strict"]["nohit"])
            self.assertEqual(row["strict"]["hit"]["price"],114)
            self.assertEqual(row["strict"]["hit"]["date"],b[3]["date"])
        b=fixture()
        b[3].update(open=103,high=116,low=99,close=113.99)
        row,=study(b)
        self.assertTrue(row["ambiguous"])
