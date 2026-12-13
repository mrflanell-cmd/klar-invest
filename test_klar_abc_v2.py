import unittest
from datetime import date,timedelta
from klar_abc_v2 import study,summary


def fixture(which="A"):
    from datetime import date,timedelta
    start=date(2025,2,1)
    bars=[dict(open=98,high=99,low=96,close=98,date=str(start+timedelta(days=i))) for i in range(71)]
    bars[47].update(open=100,high=102,low=94,close=95)
    bars[48].update(open=94,high=99,low=93,close=98)
    rays={"A":(99,98,103),"B":(101,100,103),"C":(101,101,103),"Base":(101,99,101)}
    o,l,c=rays[which]; bars[49].update(open=o,high=104,low=l,close=c)
    bars[50].update(open=106,high=110,low=99,close=95)
    bars[51].update(open=91,high=98,low=89,close=94)
    bars[52].update(open=90,high=98,low=89,close=93)
    return bars


class Contract(unittest.TestCase):
    def test_fill_day_ambiguity_keeps_two_paths(self):
        row,=study(fixture())
        self.assertEqual((row["group"],row["limit"],row["fill"],row["target"]),("A",100,100,110))
        self.assertTrue(row["ambiguous"])
        self.assertEqual(row["strict"]["hit"]["price"],110)
        self.assertEqual(row["strict"]["nohit"]["price"],90)
        self.assertEqual(row["inclusive"]["nohit"]["price"],91)
        self.assertEqual(row["strict"]["nohit"]["reason"],"SL nästa öppning")
        net=summary([row],"strict",.0025)["all"][1]
        self.assertAlmostEqual(net["low"],(-10-.0025*190)/5)
        self.assertAlmostEqual(net["high"],(10-.0025*210)/5)
        self.assertEqual(net["filled"],1)

    def test_gap_rule_and_no_late_fill(self):
        b=fixture(); b[50].update(open=95,low=94)
        row,=study(b)
        self.assertEqual(row["status"],"gap_skipped")
        self.assertNotIn("fill",row)
        b=fixture(); b[50].update(low=101,close=104)
        row,=study(b)
        self.assertEqual(row["status"],"untouched")

    def test_open_fill_unambiguous_with_planned_target(self):
        b=fixture(); b[50].update(open=99,low=95)
        row,=study(b)
        self.assertEqual((row["fill"],row["planned_risk"],row["target"]),(99,5,110))
        self.assertFalse(row["ambiguous"])
        self.assertEqual(row["strict"]["hit"],row["strict"]["nohit"])

    def test_groups_partition_same_signals_and_holdout(self):
        rows=[study(fixture(k))[0] for k in ("A","B","C","Base")]
        result=summary(rows,"strict",0)
        self.assertEqual([x["signals"] for x in result["all"]],[4,1,3,0])
        self.assertEqual([r["group"] for r in rows],["A","B","C","Grund enbart"])
        self.assertEqual(result["holdout"][0]["signals"],4)
        self.assertEqual(result["dev"][0]["signals"],0)
        self.assertTrue(all(r["order_date"]>r["date"] for r in rows))

    def test_last_stop_has_known_next_open_and_no_future_feature(self):
        b=fixture()
        for i in range(50,70): b[i].update(open=104,high=108,low=95,close=99)
        b[69].update(close=94,low=94); b[70].update(open=92,low=90)
        row,=study(b)
        self.assertEqual(row["strict"]["hit"]["price"],92)
        cutoff=b[50]["date"]
        b[70].update(close=97,high=800)
        new,=study(b)
        self.assertEqual((new["sma20"],new["sma50"],new["order_date"]),(row["sma20"],row["sma50"],cutoff))


if __name__=="__main__":
    unittest.main()
