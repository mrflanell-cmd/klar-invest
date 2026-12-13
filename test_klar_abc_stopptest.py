import unittest
from test_klar_abc_v2 import fixture
from klar_abc_stopptest import study,summary


class Stopptest(unittest.TestCase):
    def hansa(self):
        bars=fixture()
        bars[47].update(open=47.32,close=45.14,high=48,low=44.5)
        bars[48].update(open=45,close=46.50,high=47,low=44.92)
        bars[49].update(open=46.9,close=48.25,high=49,low=46)
        bars[50].update(open=50,close=45.01,high=52.20,low=45)
        for i in range(51,71): bars[i].update(open=44.5,close=44.0,high=46,low=43)
        return bars

    def test_hansa_stop_targets_and_uncertain_entry_day(self):
        row,=study(self.hansa())
        self.assertEqual(row["group"],"A")
        red,green=row["red"],row["green"]
        self.assertAlmostEqual(red["target"],51.68)
        self.assertAlmostEqual(green["target"],52.12)
        for r in (red,green):
            self.assertEqual(r["fill"],47.32)
            self.assertTrue(r["ambiguous"])
            self.assertEqual(r["strict"]["nohit"]["reason"],"SL nästa öppning")
        self.assertEqual(red["strict"]["nohit"]["date"],self.hansa()[51]["date"])
        self.assertEqual(green["strict"]["nohit"]["date"],self.hansa()[52]["date"])

    def test_gap_is_evaluated_per_stop_before_pairing(self):
        bars=self.hansa()
        bars[50].update(open=45.03)
        row,=study(bars)
        self.assertEqual(row["red"]["status"],"gap_skipped")
        self.assertEqual(row["green"]["status"],"filled")
        self.assertEqual(row["green"]["fill"],45.03)
        raw=summary([row],"strict",.0025)["all"][0]
        self.assertEqual((raw["red"]["filled"],raw["green"]["filled"],raw["paired"]),(0,1,0))
        paired=summary(study(self.hansa()),"strict",.0025)["all"][0]
        self.assertEqual((paired["red"]["filled"],paired["green"]["filled"],paired["paired"]),(1,1,1))
        self.assertLess(paired["red_paired"]["low"],paired["red_paired"]["high"])
