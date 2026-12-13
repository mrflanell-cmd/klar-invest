import unittest
from test_klar_abc_v2 import fixture
from klar_abc_v3 import study,summary


class ABCV3Tests(unittest.TestCase):
    def row(self,bclose, cclose, copen=99):
        b=fixture()
        b[48]["close"]=bclose
        b[49].update(open=copen,close=cclose)
        return study(b)[0]

    def test_exact_boundaries_and_disjoint_matrix(self):
        rows=[self.row(98,103),self.row(98,102),self.row(97.5,103),self.row(96,101),self.row(98,103,101)]
        self.assertEqual([(r["l2_mid_pass"],r["l3_open_below"],r["l3_above_high"]) for r in rows],
                         [(True,True,True),(True,True,False),(False,True,True),(False,True,False),(True,False,True)])
        s=summary(rows,"strict",.0025)["all"]
        self.assertEqual([x["signals"] for x in s[:10]],[1,1,1,1,2,2,5,3,2,4])
        self.assertTrue(all(x["ambiguous"]==x["filled"]==x["signals"] for x in s))
        self.assertEqual(len([s for s in s if s["section"]=="abc"]),8)

    def test_reject_below_red_close_or_above_red_open_and_reject_l3_equal_open(self):
        for close in (95,100.1):
            b=fixture()
            b[48].update(close=close,high=101)
            self.assertEqual(study(b),[])
        b=fixture(); b[49]["close"]=100
        self.assertEqual(study(b),[])

    def test_same_execution_fee_and_filter_are_applied(self):
        row=self.row(96,101)
        self.assertEqual((row["stop"],row["limit"],row["target"]),(95,100,110))
        self.assertEqual(row["strict"]["nohit"]["price"],90)
        self.assertEqual(row["inclusive"]["nohit"]["price"],91)
        self.assertEqual(row["strict"]["hit"]["price"],110)
        a=summary([dict(row,sma_filter=True),dict(row,sma_filter=False)],"strict",.0025,True)
        x=a["holdout"][3]
        self.assertEqual((x["signals"],x["filled"],x["ambiguous"]),(1,1,1))
        self.assertAlmostEqual(x["low"],(-10-.0025*190)/5)
        self.assertAlmostEqual(x["high"],(10-.0025*210)/5)
        self.assertEqual(a["dev"][3]["signals"],0)
