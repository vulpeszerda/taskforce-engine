"""사람 창구 — 보드 HTML과 붙여 넣은 답변 처리(issue #4)."""
import unittest

from taskforce.humanboard import apply, render

from helpers import module, project


class HumanBoard(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "AU", ["audit-request"])[1])

    def test_board_and_apply(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사해 줘"})
        self.e.take("/Leader", a)
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q?", "recommendation": "R", "reasons": "W"}, blocks=a)
        r = self.e.send("/AU", "@up:AU", "report", {"summary": "Leader 감사"})
        h = render(self.e)
        self.assertIn(d, h); self.assertIn(r, h); self.assertIn("조사해 줘", h); self.assertIn("AU 직통", h)
        out = apply(self.e, f"결정 보드 답변\n- {d} | 수정 채택 | 범위를 줄여서\n- {r} | 확인 | \n- T-999999 | 채택 | x\n")
        self.assertEqual([o[1] for o in out], ["수정 채택", "확인", "건너뜀"])
        self.assertEqual(self.e.store.ticket(d)["result"], "수정 채택 — 범위를 줄여서")
        self.assertEqual(self.e.next("/Leader")["id"], a)  # 사람의 답으로 블로커가 풀림

    def test_report_comment_becomes_feedback(self):  # issue #14
        r = self.e.send("/Leader", "@up", "report", {"summary": "감사 결과"})
        out = apply(self.e, f"- {r} | 확인 | 1)은 보류, 3)은 추가해")
        self.assertIn("피드백", out[0][2])
        fb = self.e.next("/Leader")
        self.assertEqual((fb["kind"], fb["refs"]), ("directive", [r]))
        self.assertIn("3)은 추가해", fb["body"]["text"])

    def test_hold_keeps_ticket(self):
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q"})
        out = apply(self.e, f"- {d} | 보류 | 더 생각해 볼게")
        self.assertEqual(out[0][1], "보류")
        self.assertEqual(self.e.store.ticket(d)["status"], "todo")


if __name__ == "__main__":
    unittest.main()
