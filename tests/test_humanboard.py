"""사람 창구 — 붙여 넣은 답변 처리(issue #4). 보드 화면은 대시보드(test_dashboard.py)."""
import unittest

from taskforce.core import TFError
from taskforce.humanboard import apply, choices

from helpers import module, project


class HumanBoard(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "AU", ["audit-request"])[1])

    def test_apply(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사해 줘"})
        self.e.take("/Leader", a)
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q?", "recommendation": "R", "reasons": "W"}, blocks=a)
        r = self.e.send("/AU", "@up:AU", "report", {"summary": "Leader 감사"})
        out = apply(self.e, f"결정 보드 답변\n- {d} | 수정 채택 | 범위를 줄여서\n- {r} | 확인 | \n- T-999999 | 채택 | x\n")
        self.assertEqual([o[1] for o in out], ["수정 채택", "확인", "건너뜀"])
        self.assertEqual(self.e.store.ticket(d)["result"], "수정 채택 — 범위를 줄여서")
        self.assertEqual(self.e.next("/Leader")["id"], a)  # 사람의 답으로 블로커가 풀림

    def test_apply_attachments(self):  # issue #450 — 결과 있는 답은 결과에, 보류는 스레드 note에
        db = self.e.store.db
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사해 줘"})
        self.e.take("/Leader", a)
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q?", "recommendation": "R", "reasons": "W"}, blocks=a)
        h = self.e.send("/Leader", "@up", "decision", {"question": "Q2?", "recommendation": "R", "reasons": "W"})
        img = self.e.attach_put("@outer", b"png", "ref.png")
        vid = self.e.attach_put("@outer", b"mp4", "ref.mp4")
        out = apply(self.e, f"- {d} | 채택 | 그림 참고\n- {h} | 보류 | 나중에\n", {d: [img], h: [vid]})
        self.assertEqual([o[1] for o in out], ["채택", "보류"])
        self.assertEqual([r[0] for r in db.execute("SELECT hash FROM ticket_attachments WHERE ticket_id=?", (d,))], [img])
        resolved = [x for x in self.e.store.ticket_full(a)["log"] if x["type"] == "blocker_resolved"]
        self.assertEqual(resolved[-1]["data"]["attachments"], [img])  # 담당 모듈이 tf fetch로 연다
        self.assertEqual(self.e.store.ticket(h)["status"], "todo")
        self.assertEqual([r[0] for r in db.execute("SELECT hash FROM thread_attachments WHERE ticket_id=?", (h,))], [vid])
        with self.assertRaises(Exception):  # 답 줄에 없는 티켓의 첨부는 아무것도 처리하지 않고 거절
            apply(self.e, f"- {d} | 채택 | x\n", {"T-999999": [img]})

    def test_report_comment_becomes_feedback(self):  # issue #14
        r = self.e.send("/Leader", "@up", "report", {"summary": "감사 결과"})
        out = apply(self.e, f"- {r} | 확인 | 1)은 보류, 3)은 추가해")
        self.assertIn("피드백", out[0][2])
        fb = self.e.next("/Leader")
        self.assertEqual((fb["kind"], fb["refs"]), ("directive", [r]))
        self.assertIn("3)은 추가해", fb["data"]["text"])

    def test_choices_follow_options(self):  # issue #131
        opts = [{"id": "A", "label": "작게", "effect": "x"}, {"id": "B", "label": "크게", "recommended": True}]
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q", "recommendation": "B", "reasons": "W", "options": opts})
        old = self.e.send("/Leader", "@up", "decision", {"question": "Q", "recommendation": "R", "reasons": "W"})
        r = self.e.send("/Leader", "@up", "report", {"summary": "s"})
        self.assertEqual(choices(self.e.store.ticket(d)), ["A: 작게", "B: 크게 (추천)", "기각", "보류", "다른 방향"])
        self.assertEqual(choices(self.e.store.ticket(old)), ["채택", "수정 채택", "기각", "보류"])
        self.assertEqual(choices(self.e.store.ticket(r)), ["확인", "다시 해 줘", "후속 지시"])
        out = apply(self.e, f"- {d} | 채택 | \n- {d} | 다른 방향 | \n- {d} | B | 좋아요\n")
        self.assertEqual([o[1] for o in out], ["건너뜀", "건너뜀", "B: 크게"])
        self.assertIn("코멘트가 필요", out[1][2])
        self.assertEqual(self.e.store.ticket(d)["result"], "B: 크게 — 좋아요")

    def test_string_options_become_labels(self):  # issue #172 — 옛 등록 계약은 글자 목록도 통과시킨다
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q", "options": ["지금 해도 됨", "생략"]})
        self.assertEqual(choices(self.e.store.ticket(d)), ["A: 지금 해도 됨", "B: 생략", "기각", "보류", "다른 방향"])
        out = apply(self.e, f"- {d} | B | ")
        self.assertEqual(out[0][1], "B: 생략")

    def test_report_redo_needs_note_and_sends_feedback(self):  # issue #131
        r = self.e.send("/Leader", "@up", "report", {"summary": "감사 결과"})
        self.assertEqual(apply(self.e, f"- {r} | 다시 해 줘 | ")[0][1], "건너뜀")
        out = apply(self.e, f"- {r} | 다시 해 줘 | 근거를 붙여서")
        self.assertEqual(out[0][1], "다시 해 줘")
        fb = self.e.next("/Leader")
        self.assertIn("다시 해 줘", fb["title"])
        self.assertIn("근거를 붙여서", fb["data"]["text"])

    def test_human_task_choices(self):  # issue #148 — 사람에게 맡긴 일은 결정용이 아니라 작업용 선택지
        d = self.e.send("/Leader", "@up", "decision", {"question": "launchd 재등록해 주세요", "human_task": True})
        self.assertEqual(choices(self.e.store.ticket(d)), ["했어요", "결과 붙임", "못 해요", "보류"])
        out = apply(self.e, f"- {d} | 채택 | \n- {d} | 결과 붙임 | \n- {d} | 못 해요 | \n- {d} | 결과 붙임 | exit 0\n")
        self.assertEqual([o[1] for o in out], ["건너뜀", "건너뜀", "건너뜀", "결과 붙임"])
        self.assertIn("코멘트가 필요", out[2][2])
        self.assertEqual(self.e.store.ticket(d)["result"], "결과 붙임 — exit 0")
        t = self.e.send("/Leader", "@up", "decision", {"question": "재시작해 주세요", "human_task": True})
        self.assertEqual(apply(self.e, f"- {t} | 했어요 | ")[0][1], "했어요")

    def test_relay(self):  # issue #504 — 다른 인스턴스로 넘길 일은 relay, 답은 넘겼어요·못 넘겨요(코멘트 필수)
        r = self.e.send("/Leader", "@up", "relay", {"instance": "moonlet", "text": "이 지시문을 그대로"})
        self.assertEqual(choices(self.e.store.ticket(r)), ["넘겼어요", "못 넘겨요"])
        out = apply(self.e, f"- {r} | 채택 | \n- {r} | 넘겼어요 | \n- {r} | 넘겼어요 | moonlet.LEADER-3\n")
        self.assertEqual([o[1] for o in out], ["건너뜀", "건너뜀", "넘겼어요"])
        self.assertEqual(self.e.store.ticket(r)["result"], "넘겼어요 — moonlet.LEADER-3")
        for bad in ({"instance": "moonlet"}, {"text": "x"}, {"instance": "", "text": "x"}):
            with self.assertRaises(TFError):
                self.e.send("/Leader", "@up", "relay", bad)

    def test_up_decision_needs_choice(self):  # issue #504 — 사람이 고를 것 없는 @up decision은 보낼 때 거절
        for bad in ({}, {"recommendation": "R"}, {"question": "  "}, {"options": [{"id": "A", "label": "하나뿐"}]}):
            with self.assertRaises(TFError):
                self.e.send("/Leader", "@up", "decision", bad)
        with self.assertRaisesRegex(TFError, "relay"):
            self.e.send("/Leader", "@up", "decision", {"question": "넘겨 주세요", "human_task": True, "instance": "moonlet"})
        for ok in ({"question": "Q"}, {"human_task": True}, {"options": ["A안", "B안"]}):
            self.assertTrue(self.e.send("/Leader", "@up", "decision", ok))
        self.assertTrue(self.e.send("/AU", "/Leader", "decision", {}))  # 층 안의 decision은 그대로

    def test_hold_keeps_ticket(self):
        d = self.e.send("/Leader", "@up", "decision", {"question": "Q"})
        out = apply(self.e, f"- {d} | 보류 | 더 생각해 볼게")
        self.assertEqual(out[0][1], "보류")
        self.assertEqual(self.e.store.ticket(d)["status"], "todo")


if __name__ == "__main__":
    unittest.main()
