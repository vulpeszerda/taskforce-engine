"""환경 실패(종료 코드 75, issue #48) — 실패로 세지 않고 todo로, 모듈은 1분부터 두 배씩(최대값까지) 쉬었다 다시 깨운다."""
import os
import unittest

from taskforce.runner import BACKOFF_BASE, TEMPFAIL, Runner
from taskforce.sdk import agent_module
from taskforce.sdk.claude import AgentResult, classify, retry_after

from helpers import module, project


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class TempFail(unittest.TestCase):
    def setUp(self):
        self.dir, _ = project()
        from taskforce.core import Engine
        self.clock = Clock()
        self.e = Engine(self.dir, clock=self.clock)
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.r = Runner(self.e, "unix:/nowhere")
        self.n = 0

    def run_end(self, code, summary=None, ticket=None):
        self.n += 1
        rid = f"R-{self.n:06d}"
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                       (rid, "ST", "oneshot", rid, self.clock(), "running"))
        if ticket:
            self.e.take("/ST", ticket, run_id=rid)
        self.r._end(rid, "ST", code, summary)
        return rid

    def types(self, prefix):
        return [ev for ev in self.e.observe("@outer", type_prefix=prefix)]

    def test_ticket_not_counted_and_back_to_todo(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        for _ in range(3):  # 2회 넘게 75여도 포기되지 않는다
            self.run_end(TEMPFAIL, {"failure": "quota", "error": "usage limit reached"}, ticket=t)
            self.clock.t += 10_000
            self.r.backing_off("ST")
        tk = self.e.store.ticket(t)
        self.assertEqual(tk["status"], "todo")
        self.assertEqual(tk["fail_count"], 0)
        errs = [x["text"] for x in self.e.store.thread(t) if x["type"] == "error"]
        self.assertEqual(len(errs), 3)
        self.assertIn("종류 quota", errs[0])
        self.assertIn("usage limit reached", errs[0])
        self.assertIn("다시 시도", errs[0])
        self.assertFalse(self.e.store.db.execute("SELECT id FROM tickets WHERE kind='incident'").fetchall())
        self.assertFalse(self.e.paused("ST"))
        logs = [r["type"] for r in self.e.store.db.execute("SELECT type FROM log WHERE ticket_id=?", (t,))]
        self.assertEqual(logs.count("run_tempfail"), 3)
        self.assertNotIn("run_failed", logs)

    def test_other_codes_unchanged(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.run_end(1, {"failure": "other"}, ticket=t)
        self.assertEqual(self.e.store.ticket(t)["fail_count"], 1)
        self.assertIsNone(self.e.store.meta_get("backoff:ST"))

    def test_backoff_doubles_up_to_max_and_resets(self):
        secs = []
        for _ in range(7):
            self.run_end(TEMPFAIL, {"failure": "network"})
            secs.append(self.e.store.meta_get("backoff:ST")["seconds"])
        self.assertEqual(secs, [60, 120, 240, 480, 960, 1800, 1800])  # 기본 최대 30분
        ev = self.types("module.backoff")
        self.assertEqual([x["attempt"] for x in ev if x["type"] == "module.backoff"], list(range(1, 8)))
        self.assertEqual(ev[0]["failure"], "network")
        self.run_end(0)  # 정상으로 한 번 끝나면 처음부터
        self.assertIsNone(self.e.store.meta_get("backoff:ST"))
        self.run_end(TEMPFAIL)
        self.assertEqual(self.e.store.meta_get("backoff:ST")["seconds"], BACKOFF_BASE)

    def test_max_from_config(self):
        p = os.path.join(self.e.dir, "config.toml")
        with open(p, encoding="utf-8") as f:
            text = f.read().replace('tempfail_backoff_max = "30m"', 'tempfail_backoff_max = "3m"')
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        from taskforce.core import Engine
        self.e = Engine(self.dir, clock=self.clock)
        self.r = Runner(self.e, "unix:/nowhere")
        for _ in range(4):
            self.run_end(TEMPFAIL)
        self.assertEqual(self.e.store.meta_get("backoff:ST")["seconds"], 180)

    def test_retry_after_from_summary(self):
        self.run_end(TEMPFAIL, {"failure": "quota", "retry_after": 3600})
        b = self.e.store.meta_get("backoff:ST")
        self.assertEqual(b["seconds"], 3600)
        self.assertEqual(b["until"], self.clock() + 3600)
        self.run_end(TEMPFAIL, {"failure": "quota", "retry_after": "nope"})  # 잘못된 값은 무시하고 두 배 규칙
        self.assertEqual(self.e.store.meta_get("backoff:ST")["seconds"], 120)

    def test_no_dispatch_while_backing_off(self):
        self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.run_end(TEMPFAIL)
        started = []
        self.r.start = lambda mid: started.append(mid) or "R-x"
        self.r.dispatch()
        self.assertNotIn("ST", started)
        self.assertEqual(self.e.directory()[[d["address"] for d in self.e.directory()].index("/ST")]["backoff_attempt"],
                         1)
        self.clock.t += 61
        self.r.dispatch()
        self.assertIn("ST", started)
        self.assertEqual(len(self.types("module.backoff_ended")), 1)
        self.r.dispatch()
        self.assertEqual(len(self.types("module.backoff_ended")), 1)  # 한 번만
        self.assertNotIn("backoff_until", [d for d in self.e.directory() if d["address"] == "/ST"][0])

    def test_tempfail_without_ticket_does_not_pause(self):
        for _ in range(4):  # 티켓을 잡기 전에 75로 끝나도 연속 실패 멈춤(D12)에 세지 않는다
            self.run_end(TEMPFAIL)
        self.assertFalse(self.e.paused("ST"))


class SDK(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(agent_module.exit_code(AgentResult(ok=True)), 0)
        for kind in ("quota", "auth", "network"):
            self.assertEqual(agent_module.exit_code(AgentResult(failure=kind)), 75)
        for kind in ("stall", "crash", "other", None):
            self.assertEqual(agent_module.exit_code(AgentResult(failure=kind)), 1)
        self.assertEqual(agent_module.TEMPFAIL, TEMPFAIL)

    def test_classify_still_feeds_exit(self):
        res = AgentResult(error="API Error: 401 authentication_error", exit_code=1)
        res.failure = classify(res)
        self.assertEqual(agent_module.exit_code(res), 75)

    def test_session_limit_is_quota(self):  # issue #80: claude CLI 세션 한도 문구
        res = AgentResult(text="You've hit your session limit · resets 2pm (Asia/Seoul)", exit_code=1)
        res.failure = classify(res)
        self.assertEqual(res.failure, "quota")
        self.assertEqual(agent_module.exit_code(res), 75)

    def test_retry_after(self):
        self.assertEqual(retry_after("Claude AI usage limit reached|1700003600", now=1700000000), 3600)
        self.assertIsNone(retry_after("Claude AI usage limit reached|1600000000", now=1700000000))  # 이미 지남
        self.assertEqual(retry_after('{"retry-after": 30}'), 30)
        self.assertEqual(retry_after("Retry-After: 12"), 12)
        self.assertIsNone(retry_after("usage limit reached"))
        self.assertIsNone(retry_after(""))


if __name__ == "__main__":
    unittest.main()
