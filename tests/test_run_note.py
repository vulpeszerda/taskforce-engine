"""실행 요약 note(issue #478) — 티켓이 끝났으면 결과 첫 줄, 아니면 마지막 말."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce.sdk import agent_module
from taskforce.sdk.claude import AgentResult


class FakeClient:
    after = None  # 실행 뒤 get이 돌려줄 티켓

    def call(self, op, **kw):
        if op == "claim":
            return {"id": "N-1", "kind": "build", "title": "t", "data": {}}
        if op == "get":
            if isinstance(FakeClient.after, Exception):
                raise FakeClient.after
            return FakeClient.after
        return {"text": ""}


class RunNote(unittest.TestCase):
    def note(self, after, text="Done. The ticket is closed."):
        FakeClient.after = after
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": tempfile.mkdtemp()}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", lambda p, **kw: AgentResult(ok=True, text=text)), \
                redirect_stdout(out):
            agent_module.main()
        return json.loads(out.getvalue().splitlines()[-1])["note"]

    def test_done_uses_result_first_line(self):
        self.assertEqual(self.note({"status": "done", "result": "\n고쳤다(tf issue #478)\n\n## 확인\n- PR"}),
                         "고쳤다(tf issue #478)")

    def test_dropped_uses_reason(self):
        self.assertEqual(self.note({"status": "dropped", "result": "승인 없음"}), "승인 없음")

    def test_truncated_to_200(self):
        self.assertEqual(len(self.note({"status": "done", "result": "가" * 500})), 200)

    def test_not_finished_falls_back_to_last_text(self):
        self.assertEqual(self.note({"status": "todo", "result": None}), "Done. The ticket is closed.")
        self.assertEqual(self.note({"status": "done", "result": ""}), "Done. The ticket is closed.")

    def test_get_failure_falls_back(self):
        self.assertEqual(self.note(RuntimeError("down")), "Done. The ticket is closed.")


if __name__ == "__main__":
    unittest.main()
