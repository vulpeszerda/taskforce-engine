"""알림 티켓(--fyi, issue #258) — 알림만으로는 받는 모듈을 깨우지 않고, 다음 실행이 함께 가져간다.
가장 오래된 알림이 fyi_wait를 넘기면 그 하나로 한 번 깨운다."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from helpers import module, project
from taskforce.core import TFError
from taskforce.sdk import agent_module
from taskforce.sdk.claude import AgentResult


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["report", "incident", "directive"])[1])
        self.e.register(module(self.dir, "DV", ["build"])[1])

    def fyi(self, title="알림"):
        return self.e.send("/DV", "/Leader", "report", title=title, body="참고로 알려 둔다", fyi=True)


class Wake(Base):
    def test_fyi_alone_does_not_wake(self):
        tid = self.fyi()
        self.assertEqual(self.e.store.ticket(tid)["fyi"], 1)
        self.assertIsNone(self.e.next("/Leader"))
        self.assertFalse(self.e.has_work("Leader"))
        self.assertEqual(self.e.work_count("Leader"), 0)
        self.assertEqual(self.e.work_queue("Leader"), [])

    def test_next_run_takes_fyi_along(self):
        a, b = self.fyi("하나"), self.fyi("둘")
        work = self.e.send("/DV", "/Leader", "report", title="할 일", body="결정이 필요하다")
        t = self.e.claim("/Leader", run_id="R-1")
        self.assertEqual(t["id"], work)
        got = self.e.claim_fyi("/Leader", run_id="R-1")
        self.assertEqual([x["id"] for x in got], [a, b])  # 오래된 순서
        for tid in (a, b):
            self.assertEqual(self.e.store.ticket(tid)["status"], "doing")
            self.assertEqual(self.e.store.ticket(tid)["run_id"], "R-1")
        self.assertEqual(self.e.claim_fyi("/Leader", run_id="R-2"), [])  # 이미 다 가져갔다
        self.e.done("/Leader", a, "확인: 알아 둠")
        self.assertEqual(self.e.store.ticket(a)["status"], "done")

    def test_old_fyi_wakes_once(self):
        a, b, c = self.fyi("하나"), self.fyi("둘"), self.fyi("셋")
        self.e.cfg["fyi_wait"] = 0  # 가장 오래된 알림이 기다릴 시간을 넘겼다
        self.assertEqual(self.e.work_count("Leader"), 1)  # 한 번만 깨운다 — 알림 수만큼 실행을 띄우지 않는다
        self.assertEqual([q[2] for q in self.e.work_queue("Leader")], [a])
        t = self.e.claim("/Leader", run_id="R-1")
        self.assertEqual(t["id"], a)
        self.assertTrue(t["fyi"])
        self.assertEqual([x["id"] for x in self.e.claim_fyi("/Leader", run_id="R-1")], [b, c])
        self.assertIsNone(self.e.next("/Leader"))

    def test_fyi_with_blocks_is_rejected(self):
        mine = self.e.send("/Leader", "/DV", "build", title="만들기", body="만들어 줘")
        self.e.take("/DV", mine)
        with self.assertRaisesRegex(TFError, "--blocks"):
            self.e.send("/DV", "/Leader", "report", title="x", body="y", blocks=mine, fyi=True)

    def test_normal_tickets_unchanged(self):
        tid = self.e.send("/DV", "/Leader", "report", title="보통", body="보통 보고")
        self.assertEqual(self.e.store.ticket(tid)["fyi"], 0)
        self.assertEqual(self.e.next("/Leader")["id"], tid)

    def test_board_row_marks_fyi(self):  # 화면이 기다리는 알림을 '멈춤'으로 오인하지 않게(issue #268)
        from taskforce import dashboard
        a, b = self.fyi("하나"), self.fyi("둘")
        work = self.e.send("/DV", "/Leader", "report", title="보통", body="보통 보고")
        rows = {t["id"]: t for m in dashboard.board(self.e)["modules"] for t in m["todo"]}
        wake = self.e.store.ticket(a)["created_at"] + self.e.cfg["fyi_wait"]  # 가장 오래된 알림 기준
        self.assertEqual([(rows[x]["fyi"], rows[x]["fyi_wake_at"]) for x in (a, b, work)],
                         [(True, wake), (True, wake), (False, None)])
        self.assertEqual({t["id"]: t["fyi"] for t in dashboard.tickets(self.e)["tickets"]}, {a: True, b: True, work: False})

    def test_event_marks_fyi(self):
        self.fyi()
        with open(self.e.events_path) as f:
            created = [json.loads(x) for x in f if '"ticket.created"' in x]
        self.assertTrue(created[-1].get("fyi"))


class EngineNotices(Base):
    def test_upgraded_without_migrations_is_fyi(self):
        m = {"from": "a" * 40, "to": "b" * 40, "commits": [], "packs": {"AU": ["MODULE.md"]}, "migrations": []}
        self.assertEqual(self.e.store.ticket(self.e._upgraded_ticket(m))["fyi"], 1)
        m["migrations"] = ["#258: 할 일"]
        self.assertEqual(self.e.store.ticket(self.e._upgraded_ticket(m))["fyi"], 0)

    def test_failure_incidents_still_wake(self):
        self.e.incident("DV", "연속 2회 실패")
        self.assertIsNotNone(self.e.next("/Leader"))


class FakeClient:
    ticket = None
    fyi = []
    calls = []

    def call(self, op, **kw):
        FakeClient.calls.append(op)
        if op == "claim":
            return FakeClient.ticket
        if op == "claim_fyi":
            return FakeClient.fyi
        return {"text": ""}


class SDK(unittest.TestCase):
    def run_main(self, fyi):
        FakeClient.ticket = {"id": "L-1", "kind": "report", "title": "할 일", "body": "본문", "data": {}}
        FakeClient.fyi, FakeClient.calls = fyi, []
        seen = []

        def agent(prompt, **kw):
            seen.append(prompt)
            return AgentResult(ok=True, text="끝")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": tempfile.mkdtemp()}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent), redirect_stdout(out):
            agent_module.main()
        return seen[0], json.loads(out.getvalue().splitlines()[-1])

    def test_prompt_lists_fyi(self):
        prompt, summary = self.run_main([{"id": "L-2", "from_addr": "/DV", "kind": "report", "title": "참고",
                                          "body": "알아만 둬", "data": {}}])
        self.assertIn("함께 온 알림 1개", prompt)
        self.assertIn('"id": "L-2"', prompt)
        # 닫기 예시는 결과 첫 줄 요약 기준과 맞아야 한다 — "확인: <한 줄>"은 요약 대신 확인값을 첫 줄에 쓰게 했다(issue #515)
        self.assertNotIn("확인: <한 줄>", prompt)
        self.assertIn("한 문장 요약", prompt)
        self.assertEqual(summary["handled"], ["L-1", "L-2"])

    def test_no_fyi_no_section(self):
        prompt, summary = self.run_main([])
        self.assertNotIn("함께 온 알림", prompt)
        self.assertEqual(summary["handled"], ["L-1"])

    def test_gate_pass_does_not_take_fyi(self):
        """사전 확인으로 claude 없이 끝나는 실행은 알림을 가져가지 않는다 — 처리할 에이전트가 없다."""
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write('[gates]\nreport = ["true"]\n')
        FakeClient.ticket = {"id": "L-1", "kind": "report", "title": "t", "data": {}}
        FakeClient.calls = []
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root}), \
                mock.patch.object(agent_module, "Client", FakeClient), redirect_stdout(io.StringIO()):
            agent_module.main()
        self.assertNotIn("claim_fyi", FakeClient.calls)

    def test_gate_packs_placeholder(self):
        """[gates]의 {packs}는 코어 팩 경로로 바뀐다 — 홈에 복사하지 않은 팩 파일을 찾는다(issue #263)."""
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write('[gates]\nreport = ["test", "-f", "{packs}/AU/tools/audit-gate.py"]\n')
        FakeClient.ticket = {"id": "L-1", "kind": "report", "title": "t", "data": {}}
        FakeClient.calls = []
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root}), \
                mock.patch.object(agent_module, "Client", FakeClient), redirect_stdout(io.StringIO()):
            agent_module.main()
        self.assertIn("done", FakeClient.calls)  # 종료 코드 0 — claude 없이 끝남

    def test_gate_skipped_after_blocker(self):
        """블로커가 풀려 다시 온 티켓은 사전 확인을 건너뛰고 claude가 잇는다(issue #274)."""
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write('[gates]\nreport = ["true"]\n')
        FakeClient.ticket = {"id": "L-1", "kind": "report", "title": "t", "data": {},
                             "log": [{"seq": 1, "type": "blocker_resolved", "data": {"blocker": "X-1"}}]}
        FakeClient.fyi, FakeClient.calls = [], []
        seen = []

        def agent(prompt, **kw):
            seen.append(prompt)
            return AgentResult(ok=True, text="끝")
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent), redirect_stdout(io.StringIO()):
            agent_module.main()
        self.assertEqual(len(seen), 1)  # 게이트("true", 종료 코드 0)로 끝나지 않고 claude까지 감


if __name__ == "__main__":
    unittest.main()
