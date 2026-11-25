"""한도 등으로 쉬는 모듈에서도 사전 확인([gates])은 돈다(issue #464) — claude 없이, 쉼·실패 횟수는 그대로."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import module, project
from taskforce.runner import TEMPFAIL
from taskforce.sdk import agent_module
from taskforce.server import Service, _UnixHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = [sys.executable, "-m", "taskforce.sdk.agent_module"]


class Base(unittest.TestCase):
    gates = '[gates]\nwatch = ["true"]\n'

    def setUp(self):
        self.dir, self.e = project()
        self.now = 1_000_000.0
        self.e.clock = lambda: self.now
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report", "incident"])[1])
        md, mp = module(self.dir, "M", ["watch", "work"], command=AGENT, concurrency=2)
        with open(os.path.join(md, "agent.toml"), "w") as f:
            f.write(self.gates)
        self.e.register(mp)
        self.svc = Service(self.e)
        self.r = self.svc.runner

    def rest(self, retry_after=3600):
        """도는 실행 하나가 75로 끝나 쉼이 시작(또는 늘어남)된다."""
        with self.e.store.tx() as db:
            rid = self.e.store.next_id("R")
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                       (rid, "M", "oneshot", rid, self.now, "running"))
        self.r._end(rid, "M", TEMPFAIL, {"failure": "quota", "retry_after": retry_after})

    def send(self, kind, **kw):
        return self.e.send("/Leader", "/M", kind, title="t", body="b", **kw)

    def backoff(self):
        return self.e.store.meta_get("backoff:M")

    def status(self, tid):
        return self.e.store.ticket(tid)["status"]


class EndToEnd(Base):
    """진짜 프로세스로 — 엔진이 쥐여 준 티켓의 게이트만 SDK가 돌린다."""

    def setUp(self):
        super().setUp()
        self.srv = _UnixHTTPServer(self.svc.sock, self.svc._handler())  # API만 연다 — 하트비트는 테스트가 직접 돈다
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def cycle(self):
        """디스패치 한 번 → 뜬 실행이 다 끝날 때까지. 돌려주는 값은 뜬 실행 수."""
        with mock.patch.dict(os.environ, {"PYTHONPATH": REPO + os.pathsep + os.environ.get("PYTHONPATH", "")}):
            self.r.dispatch()
        n, end = len(self.r.procs), time.time() + 30
        while self.r.procs and time.time() < end:
            self.r.poll()
            time.sleep(0.05)
        self.assertFalse(self.r.procs)
        return n

    def test_zero_closes_and_keeps_rest(self):
        self.rest()
        before = self.backoff()
        w = self.send("watch")
        self.assertEqual(self.cycle(), 1)
        self.assertEqual(self.status(w), "done")
        self.assertIn("할 일 없음", self.e.store.ticket(w)["result"])
        after = self.backoff()
        self.assertEqual((after["until"], after["attempt"], after["ended"]), (before["until"], before["attempt"], False))
        self.assertTrue(self.r.backing_off("M"))

    def test_nonzero_goes_back_once_per_rest(self):
        with open(os.path.join(self.e.home("M"), "agent.toml"), "w") as f:
            f.write('[gates]\nwatch = ["false"]\n')
        w = self.send("watch")
        self.rest()
        before = self.backoff()
        self.assertEqual(self.cycle(), 1)
        t = self.e.store.ticket(w)
        self.assertEqual((t["status"], t["run_id"], t["fail_count"], t["started_at"]), ("todo", None, 0, None))
        self.assertEqual((self.backoff()["until"], self.backoff()["attempt"]), (before["until"], before["attempt"]))
        self.assertEqual(self.r.fail_streak.get("M", 0), 0)
        self.assertNotIn("(todo → doing)", " ".join(x["text"] for x in self.e.store.thread(w)))
        self.assertEqual(self.cycle(), 0)  # 그 쉼에서 다시 안 뜬다
        self.rest(7200)  # 도는 다른 실행이 쉼을 늘려도 같은 쉼
        self.assertEqual(self.cycle(), 0)
        self.now += 7201  # 쉼이 끝나면 평소대로
        self.assertFalse(self.r.backing_off("M"))
        started = []
        with mock.patch.object(self.r, "start", lambda mid: started.append(mid)):
            self.r.dispatch()
        self.assertEqual(started, ["M"])
        self.rest()  # 새 쉼에서는 다시 한 번
        self.assertEqual([q[2] for q in self.r.gate_queue("M")], [w])


class Dispatch(Base):
    def starts(self):
        got = []
        with mock.patch.object(self.r, "start", lambda mid, gate=None: got.append((mid, gate))):
            self.r.dispatch()
        return [x for x in got if x[0] == "M"]

    def test_only_gated_kinds_start(self):
        self.send("work", priority="P0")
        self.rest()
        self.assertEqual(self.starts(), [])
        w = self.send("watch")
        self.assertEqual(self.starts(), [("M", w)])

    def test_blocker_resolved_and_woken_tickets_wait(self):
        w = self.send("watch")
        self.e.take("/M", w, run_id="R-x")
        b = self.e.send("/M", "/Leader", "report", title="q", body="b", blocks=w)
        self.e.note("/Leader", w, "한 번 봐 줘")  # 블로커는 그대로, 한 번 깨움
        self.rest()
        self.assertEqual(self.starts(), [])
        self.e.take("/Leader", b)
        self.e.done("/Leader", b, "ok")
        self.assertEqual([q[2] for q in self.e.work_queue("M")], [w])
        self.assertEqual(self.starts(), [])
        self.now += 3601
        self.assertEqual(self.starts(), [("M", None)])

    def test_paused_module_stays_silent(self):
        self.send("watch")
        self.rest()
        self.e.set_paused("M", "@outer", "멈춤")
        self.assertEqual(self.starts(), [])

    def test_concurrency_is_respected_and_claude_cap_ignored(self):
        for _ in range(3):
            self.send("watch")
        self.rest()
        with mock.patch.object(self.r, "claude_free", lambda: 0), \
                mock.patch("taskforce.runner.subprocess.Popen") as popen:
            popen.return_value.pid = 1
            self.r.dispatch()
        self.assertEqual(len(self.r.procs), 2)  # concurrency = 2
        self.assertFalse(any(p["claude"] for p in self.r.procs.values()))
        self.assertEqual(len({p["gate"]["ticket"] for p in self.r.procs.values()}), 2)
        self.r.procs.clear()

    def test_start_failure_and_tempfail_do_not_count(self):
        w = self.send("watch")
        self.rest()
        before = self.backoff()
        with mock.patch("taskforce.runner.subprocess.Popen", side_effect=OSError("없음")):
            self.r.dispatch()
        for rid_code in (1, TEMPFAIL):
            rid = f"R-9{rid_code:05d}"
            with self.e.store.tx() as db:
                db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                           (rid, "M", "oneshot", rid, self.now, "running"))
            self.e.take("/M", w, run_id=rid, gate=True)
            self.r._end(rid, "M", rid_code, None, gate={"ticket": w, "started_at": None})
        t = self.e.store.ticket(w)
        self.assertEqual((t["status"], t["fail_count"]), ("todo", 0))
        self.assertEqual((self.backoff()["until"], self.backoff()["attempt"]), (before["until"], before["attempt"]))
        self.assertFalse(self.e.paused("M"))
        self.assertFalse(self.e.store.db.execute("SELECT id FROM tickets WHERE kind='incident'").fetchall())


class SDK(unittest.TestCase):
    def test_nonzero_never_reaches_claude(self):
        root, calls = tempfile.mkdtemp(), []
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write('[gates]\nwatch = ["false"]\n')

        class C:
            def call(self, op, **kw):
                calls.append((op, kw))
                return {"id": "M-1", "kind": "watch", "title": "t", "data": {}}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root, "TF_GATE_ONLY": "M-1"}), \
                mock.patch.object(agent_module, "Client", C), \
                mock.patch.object(agent_module, "run_agent", side_effect=AssertionError("claude를 띄움")), \
                redirect_stdout(out):
            self.assertEqual(agent_module.main(), 0)
        self.assertEqual(calls, [("get", {"id": "M-1"})])  # claim·claim_fyi·done 없음
        self.assertEqual(json.loads(out.getvalue())["handled"], [])


if __name__ == "__main__":
    unittest.main()
