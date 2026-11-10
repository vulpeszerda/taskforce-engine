"""엔진 사건 경보(issue #341) — 기준을 넘으면 /LN에 signal을 한 번 보낸다."""
import time
import unittest

from taskforce.core import ALARM_WINDOW

from helpers import module, project

SIGNAL = '{"type": "object", "required": ["type"], "properties": {"type": {"enum": ["result", "feedback", "retro"]}}}'


class Alarm(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "incident"])[1])
        self.e.register(module(self.dir, "LN", ["signal"], schemas={"signal": SIGNAL})[1])

    def signals(self):
        return self.e.store.db.execute(
            "SELECT * FROM tickets WHERE to_addr='/LN' AND kind='signal' ORDER BY rowid").fetchall()

    def test_repeated_incident_signals_once_until_cleared(self):
        for _ in range(5):
            self.e.incident("ST", "같은 이유")
        self.e.incident("ST", "다른 이유")
        now = time.time()
        self.e.alarm_tick(now)
        self.e.alarm_tick(now)
        sigs = self.signals()
        self.assertEqual(len(sigs), 1)  # 넘는 동안은 한 번만
        self.assertIn("같은 이유", sigs[0]["title"])
        self.e.alarm_tick(now + ALARM_WINDOW + 1)  # 창이 지나 기준을 벗어남
        for _ in range(5):
            self.e.incident("ST", "같은 이유")
        self.e.alarm_tick(time.time())
        self.assertEqual(len(self.signals()), 2)  # 다시 넘으면 새로

    def test_dropped_burst_and_failure_rate(self):
        for i in range(10):
            self.e.event("ticket.transition", ticket=f"T-{i}", **{"from": "doing", "to": "dropped"})
        for i in range(20):
            self.e.event("run.ended", run=f"r{i}", module="ST", exit_code=1 if i < 11 else 0)
        self.e.alarm_tick(time.time())
        titles = sorted(s["title"] for s in self.signals())  # 없는 티켓(T-0…)은 refs에서 빠지고 하트비트는 안 죽는다
        self.assertEqual(titles, ["실행 실패율 급증", "포기 처리(dropped) 급증"])

    def test_below_threshold_or_no_ln(self):
        for i in range(20):
            self.e.event("run.ended", run=f"r{i}", module="ST", exit_code=1 if i < 10 else 0)  # 정확히 절반
        self.e.alarm_tick(time.time())
        self.assertEqual(self.signals(), [])
        _, e = project()
        e.register(module(self.dir, "Leader", ["directive", "incident"])[1])
        for _ in range(5):
            e.incident("ST", "x")
        e.alarm_tick(time.time())  # LN이 없으면 조용히 생략
        self.assertEqual(e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE kind='signal'").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
