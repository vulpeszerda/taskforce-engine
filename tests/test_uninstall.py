"""모듈을 층에서 빼기(issue #124) — 승인, 타이머·목록·남은 티켓 정리, 기다리던 쪽 블로커 해소, 홈 보존."""
import os
import unittest

from taskforce.core import TFError

from helpers import module, project


class Uninstall(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("DV", ["build", "ops"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.e.install(module(self.dir, "MW", ["ops"], timers=[("watch", "5m")])[0])

    def decision(self, mid="MW", by_human=True):
        body = {"question": "모듈 빼기", "module": mid}
        if by_human:
            t = self.e.send("/Leader", "@up", "decision", {**body, "approves": "uninstall"})
            self.e.done("@outer", t, "승인")
        else:
            t = self.e.send("/DV", "/Leader", "decision", body)
            self.e.take("/Leader", t)
            self.e.done("/Leader", t, "승인")
        return t

    def test_needs_registrar_and_human_approval(self):
        with self.assertRaisesRegex(TFError, "등록 담당"):
            self.e.uninstall("/Leader", "MW", self.decision())
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.uninstall("/DV", "MW", self.decision(by_human=False))
        with self.assertRaisesRegex(TFError, "data.module"):
            self.e.uninstall("/DV", "MW", self.decision(mid="Leader"))
        with self.assertRaisesRegex(TFError, "뺄 수 없어요"):
            self.e.uninstall("/DV", "Leader", self.decision(mid="Leader"))
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.uninstall("/DV", "Nope", self.decision(mid="Nope"))

    def test_removes_timers_directory_and_cancels_tickets(self):
        t = self.e.send("/Leader", "/MW", "ops", {"action": "x"}, _trusted=True)
        w = self.e.send("/Leader", "/DV", "ops", {"action": "y"}, _trusted=True)
        self.e.block("/DV", w, t)  # DV가 MW의 일을 기다린다
        appr = self.decision()
        r = self.e.uninstall("/DV", "/MW", appr)
        self.assertEqual(r["cancelled"], [t])
        self.assertEqual(self.e.store.ticket(t)["status"], "cancelled")
        self.assertEqual(self.e.store.open_blockers(w), [])  # 기다리던 쪽이 풀렸다
        self.assertNotIn("/MW", [m["address"] for m in self.e.directory()])
        self.assertFalse(self.e.store.db.execute("SELECT 1 FROM timers WHERE module='MW'").fetchone())
        ev = self.e.observe("@outer", type_prefix="module.uninstalled")[-1]
        self.assertEqual((ev["module"], ev["by"], ev["approval"], ev["cancelled"]), ("MW", "/DV", appr, [t]))
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.send("/Leader", "/MW", "ops", {"action": "x"})
        self.assertTrue(os.path.isdir(r["home"]))  # 홈은 이력으로 남는다
        clock = self.e.clock
        self.e.clock = lambda: clock() + 3600  # 타이머 시각이 지나도 티켓을 만들지 않는다
        self.e.tick_time(0)
        self.assertFalse(self.e.store.db.execute("SELECT 1 FROM tickets WHERE to_addr='/MW' AND status='todo'").fetchone())

    def test_refuses_while_running(self):
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,status,started_at) "
                       "VALUES('R-1','MW','oneshot','x','running',0)")
        with self.assertRaisesRegex(TFError, "돌고 있어요"):
            self.e.uninstall("/DV", "MW", self.decision())

    def test_reinstall_after_uninstall(self):
        self.e.uninstall("@outer", "MW", None)
        self.e.install(module(self.dir, "MW", ["ops"])[0], force=True)
        self.assertIn("/MW", [m["address"] for m in self.e.directory()])


if __name__ == "__main__":
    unittest.main()
