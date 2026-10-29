"""환경 실패(종료 코드 75, issue #48) — 실패로 세지 않고 todo로, 모듈은 1분부터 두 배씩(최대값까지) 쉬었다 다시 깨운다."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from taskforce.runner import BACKOFF_BASE, TEMPFAIL, Runner
from taskforce.sdk import agent_module
from taskforce.sdk.claude import RESET_MARGIN, AgentResult, classify, quota_left, retry_after, run_agent

from helpers import module, project, script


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


SEOUL = ZoneInfo("Asia/Seoul")
SESSION = "You've hit your session limit · resets 10:30am (Asia/Seoul)"
# 가짜 claude: 부르면 표시 파일에 한 글자 남기고, 한도 결과 줄(RESULT)로 끝난다.
FAKE_CLAUDE = """
#!{py}
import os
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "called"), "a").write("x")
print({line!r})
"""


def fake_claude(d, text):
    line = json.dumps({"type": "result", "is_error": True, "result": text})
    return script(d, "fake-claude", FAKE_CLAUDE.format(py=sys.executable, line=line))


def kst(h, m):
    return datetime(2026, 10, 29, h, m, tzinfo=SEOUL).timestamp()


class ResetClock(unittest.TestCase):
    """claude CLI의 `resets 10:30am (Asia/Seoul)`를 읽어 풀리는 시각까지 쉰다(issue #149)."""

    def test_today(self):
        self.assertEqual(retry_after(SESSION, now=kst(10, 0)), 1800 + RESET_MARGIN)
        self.assertEqual(retry_after("hit your limit · resets 2pm (Asia/Seoul)", now=kst(13, 0)), 3600 + RESET_MARGIN)
        self.assertEqual(retry_after("resets 12am (Asia/Seoul)", now=kst(23, 0)), 3600 + RESET_MARGIN)

    def test_passed_means_next_day(self):
        self.assertEqual(retry_after(SESSION, now=kst(10, 40)), 24 * 3600 - 600 + RESET_MARGIN)

    def test_unknown_zone(self):
        self.assertIsNone(retry_after("resets 10:30am (Mars/Base)", now=kst(10, 0)))


class SharedQuota(unittest.TestCase):
    """한도를 본 실행이 공용 파일에 남기면, 다른 실행은 claude를 띄우지 않고 그 시각까지 쉰다(issue #149)."""

    def setUp(self):
        self.old = os.environ["TASKFORCE_CLAUDE_QUOTA"]
        self.path = os.environ["TASKFORCE_CLAUDE_QUOTA"] = os.path.join(tempfile.mkdtemp(prefix="tf-quota-"), "q.json")
        self.dir = tempfile.mkdtemp(prefix="tf-claude-")
        self.exe = fake_claude(self.dir, SESSION)

    def tearDown(self):
        os.environ["TASKFORCE_CLAUDE_QUOTA"] = self.old

    def called(self):
        p = os.path.join(self.dir, "called")
        return open(p).read().count("x") if os.path.exists(p) else 0

    def test_first_writes_then_others_skip(self):
        res = run_agent("x", claude=self.exe)
        self.assertEqual((res.failure, self.called()), ("quota", 1))
        self.assertGreater(res.retry_after, 0)
        with open(self.path) as f:
            self.assertIn("resets 10:30am", json.load(f)["seen"])
        self.assertIsNotNone(quota_left())

        res2 = run_agent("x", claude=self.exe)
        self.assertEqual(self.called(), 1)  # 두 번째는 claude를 띄우지 않았다
        self.assertEqual(res2.failure, "quota")
        self.assertEqual(agent_module.exit_code(res2), TEMPFAIL)
        self.assertAlmostEqual(res2.retry_after, res.retry_after, delta=5)

    def test_past_or_broken_file_ignored(self):
        with open(self.path, "w") as f:
            json.dump({"until": 1, "seen": "옛 한도"}, f)
        self.assertIsNone(quota_left())
        with open(self.path, "w") as f:
            f.write("{깨짐")
        self.assertIsNone(quota_left())
        run_agent("x", claude=self.exe)
        self.assertEqual(self.called(), 1)

    def test_unknown_time_not_shared(self):
        self.exe = fake_claude(self.dir, "Claude usage limit reached")
        res = run_agent("x", claude=self.exe)
        self.assertEqual((res.failure, res.retry_after), ("quota", None))
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
