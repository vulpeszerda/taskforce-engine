"""블로커 뒤 다시 깨어난 티켓은 앞 claude 세션을 이어 붙인다(issue #259)."""
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce.sdk import agent_module, resume
from taskforce.sdk.claude import AgentResult, Tally, run_agent

from helpers import script

ARGV_CLAUDE = """
#!{py}
import json, sys
open({out!r}, "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "system", "subtype": "init", "session_id": "s-1"}}))
print(json.dumps({{"type": "result", "result": "끝", "session_id": "s-1"}}))
"""

LOG1 = [{"seq": 1, "type": "created", "data": {}}]
LOG2 = LOG1 + [{"seq": 2, "type": "blocker_resolved", "data": {"blocker": "X-9", "result": "답"}}]


class Argv(unittest.TestCase):
    def test_session_flags(self):
        d = tempfile.mkdtemp(prefix="tf-resume-")
        out = os.path.join(d, "argv.json")
        exe = script(d, "fake-claude", ARGV_CLAUDE.format(py=sys.executable, out=out))
        for kw, has_no_persist, resumed in (({}, True, None), ({"persist": True}, False, None),
                                            ({"persist": True, "resume": "s-0"}, False, "s-0")):
            res = run_agent("x", claude=exe, **kw)
            self.assertEqual(res.session_id, "s-1")
            with open(out) as f:
                argv = json.load(f)
            self.assertEqual("--no-session-persistence" in argv, has_no_persist)
            self.assertEqual(argv[argv.index("--resume") + 1] if "--resume" in argv else None, resumed)


class Decide(unittest.TestCase):
    def setUp(self):
        self.proj = tempfile.mkdtemp(prefix="tf-proj-")
        p = mock.patch.object(resume, "PROJECTS", self.proj)
        p.start()
        self.addCleanup(p.stop)
        os.makedirs(os.path.join(self.proj, "-home"))
        open(os.path.join(self.proj, "-home", "s-1.jsonl"), "w").close()
        self.rec = {"session_id": "s-1", "ended_at": 1000.0, "context_tokens": 5000, "prompt_hash": "h"}

    def test_reasons(self):
        self.assertEqual(resume.decide(self.rec, "h", now=1100), ("s-1", None))
        self.assertEqual(resume.decide(None, "h", now=1100), (None, "no_session"))
        self.assertEqual(resume.decide(self.rec, "h", now=1000 + resume.RESUME_WINDOW + 1), (None, "expired"))
        self.assertEqual(resume.decide({**self.rec, "context_tokens": resume.RESUME_MAX_CONTEXT + 1}, "h", now=1100),
                         (None, "context_too_long"))
        self.assertEqual(resume.decide(self.rec, "other", now=1100), (None, "prompt_changed"))
        self.assertEqual(resume.decide({**self.rec, "session_id": "s-2"}, "h", now=1100), (None, "no_session_file"))

    def test_delta_only_new(self):
        view = {"id": "A-1", "log": LOG2, "comments": [{"seq": 3, "text": "옛"}, {"seq": 7, "text": "새"}]}
        d = resume.delta(view, {"log_seen": 1, "thread_seen": 5})
        self.assertEqual(d, {"id": "A-1", "log": LOG2[1:], "comments": [{"seq": 7, "text": "새"}]})


class FakeClient:
    claim = get = None

    def call(self, op, **kw):
        return {"claim": FakeClient.claim, "get": FakeClient.get}.get(op, {"text": ""})


def ticket(log, status="doing", blocked=False):
    return {"id": "A-1", "kind": "ask", "title": "t", "data": {}, "log": log, "status": status,
            "thread": [{"seq": 1, "type": "system", "author": "@engine", "text": "x"}],
            "blockers": [{"blocker_id": "X-9", "resolved_at": None}] if blocked else []}


class Flow(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tf-home-")
        self.proj = tempfile.mkdtemp(prefix="tf-proj-")
        p = mock.patch.object(resume, "PROJECTS", self.proj)
        p.start()
        self.addCleanup(p.stop)
        self.calls = []

    def session_file(self, sid):
        os.makedirs(os.path.join(self.proj, "-home"), exist_ok=True)
        p = os.path.join(self.proj, "-home", sid + ".jsonl")
        open(p, "w").close()
        return p

    def run_main(self, claim, after, results):
        FakeClient.claim, FakeClient.get = claim, after
        results = list(results)

        def run(prompt, **kw):
            self.calls.append((prompt, kw.get("resume"), kw.get("persist")))
            return results.pop(0)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": self.home, "TF_HOME": self.home}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", run), redirect_stdout(out):
            code = agent_module.main()
        return code, json.loads(out.getvalue().splitlines()[-1])

    def ok(self, sid, ctx=1000):
        t = Tally()
        t.ctx = ctx
        return AgentResult(ok=True, text="끝", session_id=sid, usage={"turns": 3}, tally=t)

    def test_blocked_then_resumed_then_done(self):
        p1 = self.session_file("s-1")
        _, s = self.run_main(ticket(LOG1), ticket(LOG1, "todo", blocked=True), [self.ok("s-1", 2000)])
        self.assertEqual((s["resumed"], s["cold_reason"]), (False, "no_session"))
        rec = resume.load(self.home, "A-1")
        self.assertEqual((rec["session_id"], rec["context_tokens"], rec["log_seen"]), ("s-1", 2000, 1))
        self.assertTrue(self.calls[0][2])  # 첫 실행도 세션을 남겨 둔다

        _, s = self.run_main(ticket(LOG2), ticket(LOG2, "done"), [self.ok("s-1")])
        prompt, sid, _ = self.calls[1]
        self.assertEqual((s["resumed"], s["cold_reason"], sid), (True, None, "s-1"))
        self.assertIn("blocker_resolved", prompt)
        self.assertNotIn('"created"', prompt)  # 바뀐 것만
        self.assertIsNone(resume.load(self.home, "A-1"))  # 끝났으니 기록·세션 파일을 지운다
        self.assertFalse(os.path.exists(p1))

    def test_resumed_cost_is_increment(self):  # issue #455 — total_cost_usd는 세션 누적값
        self.session_file("s-1")

        def cost(sid, c, mc, blocked):
            r = self.ok(sid)
            r.usage = {"turns": 3, "cost_usd": c, "models": {"opus": {"output_tokens": 5, "cost_usd": mc}}}
            return r
        _, s = self.run_main(ticket(LOG1), ticket(LOG1, "todo", blocked=True), [cost("s-1", 0.5, 0.5, True)])
        self.assertEqual(s["usage"]["cost_usd"], 0.5)  # 냉시작은 그대로
        _, s = self.run_main(ticket(LOG2), ticket(LOG2, "todo", blocked=True), [cost("s-1", 1.2, 1.1, True)])
        self.assertTrue(s["resumed"])
        self.assertEqual((s["usage"]["cost_usd"], s["usage"]["models"]["opus"]["cost_usd"]), (0.7, 0.6))
        self.assertEqual(resume.load(self.home, "A-1")["cost_usd"], 1.2)  # 기록은 누적값
        _, s = self.run_main(ticket(LOG2 + [{"seq": 9, "type": "x"}]), ticket(LOG2, "done"), [cost("s-1", 1.5, 1.4, False)])
        self.assertEqual((s["usage"]["cost_usd"], s["usage"]["models"]["opus"]["cost_usd"]), (0.3, 0.3))

    def test_increment_keeps_without_record(self):
        u = {"cost_usd": 1.0}
        self.assertEqual(resume.increment(u, {"session_id": "s"}), u)  # 옛 기록
        self.assertEqual(resume.increment(u, {"cost_usd": 2.0})["cost_usd"], 1.0)  # 누적이 아니면 그대로

    def test_not_blocked_drops_session(self):
        p = self.session_file("s-1")
        _, s = self.run_main(ticket(LOG1), ticket(LOG1, "done"), [self.ok("s-1")])
        self.assertIsNone(resume.load(self.home, "A-1"))
        self.assertFalse(os.path.exists(p))

    def test_expired_is_cold(self):
        self.session_file("s-1")
        resume.save(self.home, "A-1", {"session_id": "s-1", "ended_at": time.time() - resume.RESUME_WINDOW - 5,
                                       "context_tokens": 10, "prompt_hash": "x"})
        _, s = self.run_main(ticket(LOG2), ticket(LOG2, "done"), [self.ok("s-2")])
        self.assertEqual((s["resumed"], s["cold_reason"], self.calls[0][1]), (False, "expired", None))

    def test_resume_failure_falls_back_cold(self):
        self.session_file("s-1")
        _, _ = self.run_main(ticket(LOG1), ticket(LOG1, "todo", blocked=True), [self.ok("s-1")])
        bad = AgentResult(ok=False, error="No conversation found", failure="other", exit_code=1)
        code, s = self.run_main(ticket(LOG2), ticket(LOG2, "done"), [bad, self.ok("s-2")])
        self.assertEqual((code, s["resumed"], s["cold_reason"]), (0, False, "resume_failed"))
        self.assertEqual([c[1] for c in self.calls[1:]], ["s-1", None])
        self.assertIn('"created"', self.calls[2][0])  # 냉시작은 전체 티켓


class Prune(unittest.TestCase):
    def test_closed_or_old_or_other_home(self):
        proj = tempfile.mkdtemp(prefix="tf-proj-")
        with mock.patch.object(resume, "PROJECTS", proj):
            os.makedirs(os.path.join(proj, "-h"))
            mine, other = tempfile.mkdtemp(), tempfile.mkdtemp()
            now = time.time()
            for home, tid, sid, at in ((mine, "A-1", "s-open", now), (mine, "A-2", "s-closed", now),
                                       (mine, "A-3", "s-old", now - resume.KEEP - 1), (other, "A-2", "s-other", now)):
                open(os.path.join(proj, "-h", sid + ".jsonl"), "w").close()
                resume.save(home, tid, {"session_id": sid, "ended_at": at})
            n = resume.prune([mine], lambda tid: tid != "A-2", now)
            self.assertEqual(n, 2)
            self.assertEqual(sorted(os.listdir(os.path.join(proj, "-h"))), ["s-open.jsonl", "s-other.jsonl"])
            self.assertIsNotNone(resume.load(other, "A-2"))


if __name__ == "__main__":
    unittest.main()
