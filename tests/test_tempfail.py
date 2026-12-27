"""환경 실패(종료 코드 75, issue #48) — 실패로 세지 않고 todo로, 모듈은 1분부터 두 배씩(최대값까지) 쉬었다 다시 깨운다."""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from taskforce.runner import BACKOFF_BASE, TEMPFAIL, Runner
from taskforce.sdk import agent_module
from taskforce import dashboard
from taskforce.sdk.claude import RESET_MARGIN, AgentResult, classify, claude_quota, quota_left, retry_after, run_agent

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

    def test_board_shows_concurrency_and_backoff(self):  # issue #284: human 창구가 대기 이유를 보이게
        self.run_end(TEMPFAIL)
        mods = {m["address"]: m for m in dashboard.board(self.e)["modules"]}
        self.assertEqual(mods["/ST"]["concurrency"], 1)
        self.assertEqual(mods["/ST"]["backoff_attempt"], 1)
        self.assertIn("backoff_until", mods["/ST"])
        self.assertNotIn("backoff_until", mods["/Leader"])
        self.clock.t += 61
        self.assertNotIn("backoff_until", {m["address"]: m for m in dashboard.board(self.e)["modules"]}["/ST"])

    def timer_skips(self, failure, prepare=None):
        """정기 티켓을 failure로 쉬게 한 뒤 쉬는 동안 일정이 세 번 돌아온 때의 (incident 수, 다시 돌리는 함수)."""
        self.e.register(module(self.dir, "ST", ["recall"], timers=[("sweep", "30m")])[1])

        def tick():
            self.e.store.db.execute("UPDATE timers SET next_at=0")
            self.e.tick_time(1)
            return self.e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE kind='incident'").fetchone()[0]
        tick()
        t = self.e.next("/ST")["id"]
        self.run_end(TEMPFAIL, {"failure": failure, "retry_after": 3600}, ticket=t)
        if prepare:
            prepare(t)
        for _ in range(3):
            n = tick()
        self.assertEqual(len(self.types("timer.skipped")), 3)  # 기록은 늘 남긴다
        return n, tick

    def test_timer_skips_not_counted_while_quota_backoff(self):  # issue #547
        n, tick = self.timer_skips("quota")
        self.assertEqual(n, 0)
        self.clock.t += 3601  # 쉼이 끝났는데도 멈춰 있으면 연속 2번째에 알린다
        self.assertEqual(tick(), 0)
        self.assertEqual(tick(), 1)

    def test_timer_skips_counted_for_auth_backoff(self):  # 사람이 손대야 풀린다(issue #547)
        self.assertEqual(self.timer_skips("auth")[0], 1)

    def test_timer_skips_counted_when_blocked_in_quota_backoff(self):  # 쉼이 끝나도 풀리지 않는다(issue #547)
        def block(t):
            b = self.e.send("/ST", "/Leader", "report", {})
            with self.e.store.tx() as db:
                db.execute("INSERT INTO blockers(ticket_id, blocker_id) VALUES(?,?)", (t, b))
        self.assertEqual(self.timer_skips("quota", block)[0], 1)

    def test_timer_skips_counted_when_ticket_paused_in_quota_backoff(self):  # issue #547
        def pause(t):
            with self.e.store.tx() as db:
                db.execute("UPDATE tickets SET status='paused' WHERE id=?", (t,))
        self.assertEqual(self.timer_skips("quota", pause)[0], 1)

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


WEEKLY = "You've hit your weekly limit · resets Nov 2 at 7pm (Asia/Seoul)"


class WeeklyLimit(unittest.TestCase):
    """창 이름과 상관없이 `hit your … limit`은 사용량 한도, 날짜가 있는 풀리는 시각도 읽는다(issue #238)."""

    def test_any_window_is_quota(self):
        for text in (WEEKLY, "You've hit your monthly limit", "You've hit your limit · resets 2pm (Asia/Seoul)"):
            res = AgentResult(text=text, exit_code=1)
            res.failure = classify(res)
            self.assertEqual(res.failure, "quota", text)
            self.assertEqual(agent_module.exit_code(res), 75)

    def test_reset_with_date(self):
        now = datetime(2026, 10, 31, 12, 0, tzinfo=SEOUL).timestamp()
        until = datetime(2026, 11, 2, 19, 0, tzinfo=SEOUL).timestamp()
        self.assertEqual(retry_after(WEEKLY, now=now), until - now + RESET_MARGIN)

    def test_date_without_year_means_next(self):  # 이미 지난 날짜면 다음 해
        now = datetime(2026, 11, 3, 0, 0, tzinfo=SEOUL).timestamp()
        until = datetime(2027, 11, 2, 19, 0, tzinfo=SEOUL).timestamp()
        self.assertEqual(retry_after(WEEKLY, now=now), until - now + RESET_MARGIN)
        self.assertIsNone(retry_after("resets Feb 30 at 7pm (Asia/Seoul)", now=now))
        self.assertIsNone(retry_after("resets Nov 2 at 7pm (Mars/Base)", now=now))


class ReviveQuotaDrops(unittest.TestCase):
    """weekly limit을 실패로 세어 포기한 티켓은 새 엔진이 처음 뜰 때 한 번 todo로 되돌린다(issue #238)."""

    def setUp(self):
        self.dir, _ = project()
        from taskforce.core import Engine
        self.Engine = Engine
        self.e = Engine(self.dir)
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.r = Runner(self.e, "unix:/nowhere")
        self.n = 0

    def fail_twice(self, *errors):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        for err in errors:
            self.n += 1
            rid = f"R-{self.n:06d}"
            with self.e.store.tx() as db:
                db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                           (rid, "ST", "oneshot", rid, time.time(), "running"))
            self.e.take("/ST", t, run_id=rid)
            self.r._end(rid, "ST", 1, {"failure": "other", "error": err})
        self.assertEqual(self.e.store.ticket(t)["status"], "dropped")
        return t

    def test_revives_once_and_only_weekly(self):
        weekly = self.fail_twice(WEEKLY, WEEKLY)
        mixed = self.fail_twice("boom", WEEKLY)
        session = self.fail_twice("You've hit your session limit", "You've hit your session limit")
        incidents = self.e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE kind='incident'").fetchone()[0]
        self.assertEqual(self.e.revive_quota_drops(), [weekly])
        t = self.e.store.ticket(weekly)
        self.assertEqual((t["status"], t["fail_count"], t["run_id"]), ("todo", 0, None))
        self.assertEqual(self.e.store.ticket(mixed)["status"], "dropped")
        self.assertEqual(self.e.store.ticket(session)["status"], "dropped")
        self.assertEqual(self.e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE kind='incident'").fetchone()[0],
                         incidents)
        ev = [x for x in self.e.observe("@outer", type_prefix="ticket.transition")
              if x.get("ticket") == weekly and x.get("from") == "dropped"]
        self.assertEqual([(x["to"], x["by"]) for x in ev], [("todo", "@engine")])
        # 다시 띄워도 한 번뿐 — 같은 일이 또 생겨도 되돌리지 않는다
        again = self.fail_twice(WEEKLY, WEEKLY)
        self.assertEqual(self.Engine(self.dir).revive_quota_drops(), [])
        self.assertEqual(self.e.store.ticket(again)["status"], "dropped")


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


FAKE_STREAM = """
#!{py}
for line in {lines!r}:
    print(line)
"""


class UsageState(unittest.TestCase):
    """claude CLI의 rate_limit_event 줄에서 정해 둔 칸만 모아 human board의 claude_quota로 내보낸다(issue #186)."""

    def setUp(self):
        self.old = {k: os.environ[k] for k in ("TASKFORCE_CLAUDE_QUOTA", "TASKFORCE_CLAUDE_USAGE")}
        d = tempfile.mkdtemp(prefix="tf-usage-")
        self.quota = os.environ["TASKFORCE_CLAUDE_QUOTA"] = os.path.join(d, "q.json")
        self.usage = os.environ["TASKFORCE_CLAUDE_USAGE"] = os.path.join(d, "u.json")
        self.dir = tempfile.mkdtemp(prefix="tf-claude-")

    def tearDown(self):
        os.environ.update(self.old)

    def run_stream(self, *events):
        lines = [json.dumps(e) for e in events] + [json.dumps({"type": "result", "result": "끝"})]
        return run_agent("x", claude=script(self.dir, "fake-claude", FAKE_STREAM.format(py=sys.executable, lines=lines)))

    def event(self, kind, **info):
        return {"type": "rate_limit_event", "session_id": "비밀아님", "uuid": "u-1",
                "rate_limit_info": {"rateLimitType": kind, "isUsingOverage": False, **info}}

    def test_keeps_only_fixed_fields_per_window(self):
        res = self.run_stream(self.event("five_hour", status="allowed", resetsAt=1793359200, utilization=0.62),
                              self.event("seven_day", status="allowed_warning", resetsAt=1793900000))
        self.assertTrue(res.ok)
        with open(self.usage) as f:
            saved = json.load(f)["windows"]
        self.assertEqual(set(saved), {"five_hour", "seven_day"})
        for w in saved.values():
            self.assertEqual(set(w), {"type", "status", "utilization", "resets_at", "at"})  # 원문 칸(session_id 등)은 없다
        self.assertEqual((saved["five_hour"]["utilization"], saved["five_hour"]["resets_at"]), (0.62, 1793359200))
        self.assertIsNone(saved["seven_day"]["utilization"])  # 오지 않으면 null

        self.run_stream(self.event("five_hour", status="rejected", resetsAt=1793359200, utilization=1.0))
        got = {w["type"]: w for w in claude_quota()["windows"]}
        self.assertEqual((got["five_hour"]["status"], got["seven_day"]["status"]), ("rejected", "allowed_warning"))

    def test_old_cli_without_event_leaves_board_empty(self):
        self.run_stream()
        self.assertFalse(os.path.exists(self.usage))
        self.assertIsNone(claude_quota())
        e = project()[1]
        self.assertIsNone(dashboard.board(e)["claude_quota"])

    def test_board_has_limited_until_without_seen(self):
        with open(self.quota, "w") as f:
            json.dump({"until": time.time() + 600, "seen": "You've hit your session limit 원문"}, f)
        q = dashboard.board(project()[1])["claude_quota"]
        self.assertEqual(q["windows"], [])
        self.assertAlmostEqual(q["limited_until"], time.time() + 600, delta=5)
        self.assertNotIn("session limit", json.dumps(q))
        with open(self.quota, "w") as f:
            json.dump({"until": time.time() - 1, "seen": "지난 한도"}, f)
        self.assertIsNone(claude_quota())


if __name__ == "__main__":
    unittest.main()
