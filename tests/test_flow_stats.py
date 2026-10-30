"""흐름 지표 tf observe --stats(issue #179) — 관찰 기록을 받는 쪽·종류별 대기·처리 시간·run_min·거절로 집계한다."""
import unittest

from taskforce.core import TFError

from helpers import module, project


class FlowStats(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report", "incident"]), ("AU", ["audit-request"]),
                         ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.now = 1_800_000_000.0
        self.e.clock = lambda: self.now

    def at(self, minutes):
        self.now = 1_800_000_000.0 + minutes * 60

    def test_wait_lead_run_rewakes_outcomes(self):
        self.at(0)
        a = self.e.send("/Leader", "/ST", "recall", {})
        b = self.e.send("/Leader", "/ST", "recall", {})
        self.at(2)
        self.e.take("/ST", a)                       # a 대기 2분
        self.at(5)
        x = self.e.send("/ST", "/Leader", "report", {}, blocks=a)  # a 내려놓음(doing 3분)
        self.e.take("/Leader", x)
        self.at(6)
        self.e.done("/Leader", x, "ok")
        self.e.take("/ST", a)                       # 다시 깨어남
        self.at(10)
        self.e.done("/ST", a, "ok")                 # doing 4분, 처리 10분
        self.e.take("/ST", b)                       # b 대기 10분
        self.at(11)
        self.e.drop("/ST", b, "못 함")              # doing 1분, 처리 11분
        with self.assertRaises(TFError):
            self.e.send("/Leader", "/ST", "build", {})

        r = self.e.flow_stats("/AU")
        st = next(g for g in r["groups"] if g["to"] == "/ST" and g["kind"] == "recall")
        self.assertEqual(st["received"], 2)
        self.assertEqual(st["wait_min"], {"p50": 2.0, "p90": 10.0, "n": 2})
        self.assertEqual(st["lead_min"], {"p50": 10.0, "p90": 11.0, "n": 2})
        self.assertEqual(st["run_min"], 8.0)
        self.assertEqual(st["rewakes"], 1)
        self.assertEqual(st["outcomes"], {"done": 1, "dropped": 1})
        self.assertEqual(st["open"], 0)
        self.assertEqual(r["groups"][0]["to"], "/ST")  # run_min 큰 순
        rej = next(g for g in r["groups"] if g["kind"] == "build")
        self.assertEqual(rej["received"], 0)
        self.assertEqual(sum(rej["rejected"].values()), 1)
        self.assertEqual(r["total"], {"received": 3, "run_min": 9.0, "rejected": 1})

    def test_window_and_permission(self):
        self.at(0)
        self.e.send("/Leader", "/ST", "recall", {})
        since = self.e.observe("/Leader")[-1]["at"]
        self.at(120)
        self.e.send("/Leader", "/ST", "recall", {})
        later = self.e.observe("/Leader")[-1]["at"]
        self.assertEqual(self.e.flow_stats("/Leader", until=later)["total"]["received"], 1)
        self.assertEqual(self.e.flow_stats("/Leader", since=later)["total"]["received"], 1)
        self.assertEqual(self.e.flow_stats("/Leader", since=since)["total"]["received"], 2)
        open_ = self.e.flow_stats("/Leader")["groups"][0]
        self.assertEqual((open_["open"], open_["wait_min"]["p50"]), (2, None))
        with self.assertRaisesRegex(TFError, "Leader·AU만"):
            self.e.flow_stats("/ST")


if __name__ == "__main__":
    unittest.main()
