"""엔진 전체 사건(issue #45) — 순번 seq, 실시간 구독(subscribe·watch), "*" 훅과 대상 요약, 연속 실패 훅 쉬기."""
import io
import json
import os
import threading
import time
import unittest

from taskforce.cli import watch
from taskforce.core import Engine, TFError
from taskforce.runner import Runner

from helpers import module, project, script


def _wait(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


class Seq(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report"]), ("AU", ["audit-request"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def test_every_event_gets_increasing_seq_across_processes(self):
        other = Engine(self.dir)  # 같은 층을 여는 다른 프로세스(taskforce pause 등)와 같은 처지
        for i in range(5):
            (self.e if i % 2 else other).send("/Leader", "/AU", "audit-request", {})
        seqs = [ev["seq"] for ev in _lines(self.e.events_path)]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        self.assertEqual(self.e.last_seq(), seqs[-1])

    def test_old_log_without_seq_continues(self):
        with open(self.e.events_path, "w") as f:  # 순번이 생기기 전 기록
            f.write('{"at": "2026-01-01T00:00:00+0900", "type": "engine.started"}\n')
        self.e.event("x.one")
        self.e.event("x.two")
        self.assertEqual([ev.get("seq") for ev in _lines(self.e.events_path)], [None, 1, 2])
        self.assertEqual([ev["type"] for ev in self.e.events_after(0)], ["x.one", "x.two"])

    def test_prune_keeps_last_line_so_seq_continues(self):
        last = self.e.last_seq()
        self.assertGreater(self.e._prune_events(time.time() + 10), 0)  # 전부 오래된 것으로
        self.assertEqual(len(_lines(self.e.events_path)), 1)
        self.e.event("x.after")
        self.assertEqual(_lines(self.e.events_path)[-1]["seq"], last + 1)

    def test_subscribe_filters_and_resumes(self):
        start = self.e.subscribe("@outer")["seq"]  # since_seq 없음 = 지금 위치
        tid = self.e.send("/Leader", "/AU", "audit-request", {})
        self.e.take("/AU", tid)
        self.e.pause("@outer", "AU", "점검")
        r = self.e.subscribe("/AU", start, ["ticket.transition", "module"], timeout=0)
        self.assertEqual([ev["type"] for ev in r["events"]], ["ticket.transition", "module.paused"])
        self.assertEqual(r["seq"], self.e.last_seq())
        r2 = self.e.subscribe("/Leader", start, "*", timeout=0, limit=1)  # 나눠 받기
        self.assertEqual(len(r2["events"]), 1)
        self.assertEqual(r2["seq"], r2["events"][0]["seq"])
        with self.assertRaises(TFError):
            self.e.subscribe("/X", 0)

    def test_subscribe_waits_for_new_event(self):
        cur = self.e.last_seq()
        threading.Timer(0.3, lambda: self.e.event("x.later")).start()
        t0 = time.time()
        r = self.e.subscribe("@outer", cur, timeout=5)
        self.assertLess(time.time() - t0, 3)
        self.assertEqual([ev["type"] for ev in r["events"]], ["x.later"])

    def test_watch_prints_lines_and_resumes_by_seq(self):
        cut = self.e.last_seq()
        a = self.e.send("/Leader", "/AU", "audit-request", {})
        self.e.take("/AU", a)
        out = io.StringIO()
        watch(self.e, ["ticket.transition"], cut, out=out, until=lambda: out.getvalue().count("\n") >= 1, poll=0.1)
        got = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([(g["type"], g["ticket"]) for g in got], [("ticket.transition", a)])
        # 끊겼다가 마지막 순번으로 다시 붙으면 그 사이 사건부터 이어진다
        self.e.done("/AU", a, "끝")
        out2 = io.StringIO()
        watch(self.e, None, got[-1]["seq"], out=out2, until=lambda: "ticket.transition" in out2.getvalue(), poll=0.1)
        types = [json.loads(x)["type"] for x in out2.getvalue().splitlines()]
        self.assertIn("ticket.transition", types)
        self.assertTrue(all(json.loads(x)["seq"] > got[-1]["seq"] for x in out2.getvalue().splitlines()))

    def test_missing_events_filled(self):
        self.e.attach_put("/AU", b"hello", name="a.txt")
        ev = [x for x in _lines(self.e.events_path) if x["type"] == "attachment.stored"]
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["by"], ev[0]["size"], ev[0]["new"]), ("/AU", 5, True))
        self.assertNotIn("hello", json.dumps(ev))


class AllHooks(unittest.TestCase):
    def setUp(self):
        self.dir, _ = project()
        self.out = os.path.join(self.dir, "hook.out")
        script(self.dir, "notify.sh", f"""
            #!/bin/sh
            cat >> {self.out}
        """)

    def _engine(self, hooks_toml):
        with open(os.path.join(self.dir, ".taskforce", "config.toml"), "a") as f:
            f.write("\n" + hooks_toml)
        return Engine(self.dir)

    def test_star_hook_gets_ticket_run_module_engine_events_with_summaries(self):
        e = self._engine('[[hooks]]\non = ["*"]\ncommand = ["./notify.sh"]\n')
        md, p = module(self.dir, "W", ["job"])
        script(md, "run", """
            #!/bin/sh
            echo '{"handled": ["W-1"], "note": "비밀 내용", "usage": {"agent": "claude", "cost_usd": 0.5}}'
        """)
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]),):
            e.register(module(self.dir, mid, acc)[1])
        e.register(p)
        tid = e.send("/Leader", "/W", "job", {"secret": "본문"})
        r = Runner(e, "unix:/nonexistent")
        rid = r.start("W")
        self.assertTrue(_wait(lambda: (r.poll(), not r.procs)[1]))
        e.pause("@outer", "W", "점검")
        e.request_restart("@outer", "테스트")
        self.assertTrue(_wait(lambda: any(g["type"] == "engine.restart_requested" for g in _lines(self.out))))
        got = _lines(self.out)
        types = {g["type"] for g in got}
        for t in ("module.registered", "ticket.created", "run.started", "run.ended", "module.paused",
                  "engine.restart_requested"):
            self.assertIn(t, types)
        ended = next(g for g in got if g["type"] == "run.ended")
        self.assertEqual(ended["run_info"]["id"], rid)
        self.assertEqual(ended["run_info"]["module"], "W")
        self.assertEqual(ended["run_info"]["exit_code"], 0)
        self.assertEqual(ended["run_info"]["usage"], {"agent": "claude", "cost_usd": 0.5})
        self.assertEqual(ended["module_info"]["id"], "W")
        paused = next(g for g in got if g["type"] == "module.paused")
        self.assertEqual((paused["module_info"]["paused"], paused["module_info"]["paused_by"]), (True, "@outer"))
        eng = next(g for g in got if g["type"] == "engine.restart_requested")
        self.assertEqual(eng["engine_info"]["restart_pending"]["reason"], "테스트")
        created = next(g for g in got if g["type"] == "ticket.created")
        self.assertEqual(created["ticket_info"]["id"], tid)
        self.assertNotIn("본문", json.dumps(got, ensure_ascii=False))
        self.assertNotIn("비밀 내용", json.dumps([g.get("run_info") for g in got], ensure_ascii=False))
        self.assertTrue(all(isinstance(g["seq"], int) for g in got))

    def test_failing_hook_pauses_then_retries(self):
        script(self.dir, "fail.sh", """
            #!/bin/sh
            exit 1
        """)
        e = self._engine('[[hooks]]\non = ["x"]\ncommand = ["./fail.sh"]\n')
        e.hooks.fail_limit, e.hooks.pause_first = 2, 0.5
        kinds = lambda t: [ev for ev in _lines(e.events_path) if ev["type"] == t]  # noqa: E731
        e.event("x.1")
        e.event("x.2")
        self.assertTrue(_wait(lambda: len(kinds("hook.paused")) == 1))
        p = kinds("hook.paused")[0]
        self.assertEqual((p["hook"], p["failures"], p["seconds"]), (0, 2, 0.5))
        e.event("x.3")  # 쉬는 동안 — 보내지 않고 건너뛴다
        time.sleep(0.2)
        self.assertEqual(len(kinds("hook.failed")), 2)
        time.sleep(0.5)
        e.event("x.4")  # 쉬는 시간이 끝남 — 다시 보낸다
        self.assertTrue(_wait(lambda: len(kinds("hook.failed")) == 3))
        self.assertEqual(kinds("hook.resumed")[0]["skipped"], 1)


if __name__ == "__main__":
    unittest.main()
