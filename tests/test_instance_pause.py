"""인스턴스 전체 멈춤·다시 켜기(issue #448) — 멈춘 동안 실행·타이머·자동 업그레이드 없음, 켤 때 업그레이드 한 번."""
import io
import os
import time
import unittest
from contextlib import redirect_stdout

from taskforce import cli, dashboard, nodes
from taskforce.core import Engine, TFError
from taskforce.runner import Runner

from helpers import module, project, script


def _wait(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class InstancePause(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.now = [1_000_000.0]
        self.e.clock = lambda: self.now[0]
        self.upgrades = []
        self.e._auto_upgrade = lambda: self.upgrades.append(self.now[0])

    def timer_module(self):
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "60s")])[1])

    def timer_tickets(self):
        return self.e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE from_addr='@timer'").fetchone()[0]

    def finish_resume(self):
        self.e.tick_time(0)
        if self.e._upgrading:
            self.e._upgrading.join(5)

    def test_only_human(self):
        for mid in ("Leader", "DV"):
            self.e.register(module(self.dir, mid, ["ask"])[1])
        with self.assertRaises(TFError):
            self.e.pause_instance("/Leader")
        r = self.e.pause_instance("@outer", "할 일 없음")
        self.assertEqual((r["paused"], r["by"], r["reason"]), (True, "@outer", "할 일 없음"))
        with self.assertRaises(TFError):
            self.e.pause_instance("@outer")
        with self.assertRaises(TFError):
            self.e.resume_instance("/DV")
        self.assertTrue(Engine(self.dir).instance_paused())  # meta에 남아 엔진을 다시 열어도 그대로

    def test_no_timer_tickets_or_upgrade_while_paused(self):
        self.timer_module()
        self.e.auto_upgrade = True
        self.e.pause_instance("@outer")
        for _ in range(5):
            self.now[0] += 86400
            self.e.tick_time(1)
        self.assertEqual(self.timer_tickets(), 0)
        self.assertEqual(self.upgrades, [])
        self.assertIsNone(self.e._upgrading)

    def test_no_new_runs_while_paused(self):
        md, mp = module(self.dir, "M", ["ask"])
        script(md, "run", "#!/bin/sh\nexit 0\n")
        self.e.register(mp)
        self.e.send("@outer", "/M", "ask", {}, _trusted=True)
        r = Runner(self.e, "unix:/nonexistent")
        self.e.pause_instance("@outer")
        r.dispatch()
        self.assertEqual(r.procs, {})
        self.e.resume_instance("@outer")
        r.dispatch()  # 다시 켰어도 업그레이드 한 번을 끝내기 전에는 아직
        self.assertEqual(r.procs, {})
        self.finish_resume()
        r.dispatch()
        self.assertEqual(len(r.procs), 1)
        _wait(lambda: (r.poll() or True) and not r.procs)

    def test_resume_upgrades_once_then_timers_from_resume_time(self):
        self.timer_module()
        self.e.auto_upgrade = True
        self.e.pause_instance("@outer")
        self.now[0] += 10 * 86400  # 놓친 회차가 아주 많다
        r = self.e.resume_instance("@outer")
        self.assertEqual(r["upgrade"], "pending")
        resumed = self.now[0]
        nxt = self.e.store.db.execute("SELECT next_at FROM timers WHERE module='LN'").fetchone()[0]
        self.assertEqual(nxt, resumed + 60)  # 다시 켠 시각 기준 다음 회차
        self.finish_resume()
        self.assertEqual(self.upgrades, [resumed])
        self.assertIsNone(self.e.store.meta_get("instance:resuming"))
        self.assertGreater(self.e.store.meta_get("upgrade:next_at"), resumed)
        self.finish_resume()  # 다시 하트비트가 와도 또 올리지 않는다(주기 확인은 다음 cron에)
        self.assertEqual(self.upgrades, [resumed])
        self.assertEqual(self.timer_tickets(), 0)  # 몰아 돌리지 않음
        self.now[0] += 61
        self.e.tick_time(1)
        self.assertEqual(self.timer_tickets(), 1)

    def test_human_directive_accepted_with_notice(self):
        self.e.register(module(self.dir, "Leader", ["directive"])[1])
        self.e.pause_instance("@outer")
        r = dashboard.act(self.e, "send", {"text": "이거 해 줘"})
        self.assertTrue(self.e.store.ticket(r["id"]))
        self.assertEqual(r["notice"], self.e.INSTANCE_PAUSED_NOTICE)
        self.assertTrue(dashboard.summary(self.e)["paused"])
        dashboard.act(self.e, "instance_resume", {})
        self.assertNotIn("notice", dashboard.act(self.e, "send", {"text": "또"}))
        self.assertIsNone(dashboard.summary(self.e)["paused"])

    def test_node_state_shows_paused(self):
        nodes.register(self.e, 30)
        me = lambda: next(n for n in nodes.listing() if n["path"] == self.e.project)  # noqa: E731
        self.assertEqual(me()["state"], "running")
        self.e.pause_instance("@outer")
        self.assertEqual(me()["state"], "paused")
        self.assertTrue(me()["alive"])  # 엔진은 살아 있다
        nodes.touch(self.e)
        self.assertEqual(me()["state"], "paused")
        self.e.resume_instance("@outer")
        self.assertEqual(me()["state"], "running")

    def test_cli(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertIn(cli.engine_main(["instance", "pause", self.dir, "--reason", "쉼"]), (None, 0))
        self.assertTrue(Engine(self.dir).instance_paused())
        with redirect_stdout(io.StringIO()):
            cli.engine_main(["instance", "resume", self.dir])
        self.assertIsNone(Engine(self.dir).instance_paused())


if __name__ == "__main__":
    unittest.main()
