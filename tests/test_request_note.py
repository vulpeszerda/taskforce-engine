"""요청 쪽 note를 주인이 놓치지 않게 — doing이면 끝내기 전에 보여 주고, 끝났으면 다시 열고, 기다리면 깨운다(issue #302)."""
import unittest

from taskforce.core import TFError

from helpers import module, project


class RequestNote(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.a = self.e.send("@outer", "/Leader", "directive", {"text": "탭바 옮겨 줘"})

    def test_doing_done_held_once(self):
        self.e.note("@outer", self.a, "먼저 읽은 지시")  # 꺼내기 전 note는 프롬프트에 들어갔다
        self.e.take("/Leader", self.a)
        self.e.note("/Leader", self.a, "작업 중")  # 주인 note는 상관없다
        self.e.note("@outer", self.a, "스낵바도 같이")
        with self.assertRaisesRegex(TFError, "스낵바도 같이") as cm:
            self.e.done("/Leader", self.a, "탭바만 옮겼다")
        self.assertNotIn("먼저 읽은 지시", str(cm.exception))
        self.assertEqual(self.e.store.ticket(self.a)["status"], "doing")
        self.assertEqual(self.e.done("/Leader", self.a, "둘 다 옮겼다")["status"], "done")

    def test_doing_drop_and_block_held(self):
        self.e.take("/Leader", self.a)
        self.e.note("@outer", self.a, "취소하지 마")
        with self.assertRaisesRegex(TFError, "취소하지 마"):
            self.e.drop("/Leader", self.a, "못 함")
        self.e.note("@outer", self.a, "DV에 맡겨")
        with self.assertRaisesRegex(TFError, "DV에 맡겨"):
            self.e.send("/Leader", "/DV", "build", {}, blocks=self.a)
        self.assertEqual(self.e.store.open_blockers(self.a), [])  # 막힌 send는 티켓을 만들지 않는다
        self.e.send("/Leader", "/DV", "build", {}, blocks=self.a)
        self.assertEqual(self.e.store.ticket(self.a)["status"], "todo")

    def test_block_command_held(self):
        r = self.e.send("/Leader", "/DV", "build", {})
        self.e.take("/Leader", self.a)
        self.e.note("@outer", self.a, "잠깐")
        with self.assertRaisesRegex(TFError, "잠깐"):
            self.e.block("/Leader", self.a, r)
        self.assertEqual(self.e.block("/Leader", self.a, r)["status"], "todo")

    def test_done_reopens(self):
        for end in ("done", "dropped"):
            with self.subTest(end=end):
                a = self.e.send("@outer", "/Leader", "directive", {"text": "고쳐 줘"})
                self.e.take("/Leader", a)
                getattr(self.e, "done" if end == "done" else "drop")("/Leader", a, "끝")
                self.e.note("/Leader", a, "회고")  # 주인 note로는 다시 열지 않는다
                self.assertEqual(self.e.store.ticket(a)["status"], end)
                self.e.note("@outer", a, "이것도 봐 줘")
                t = self.e.store.ticket_full(a)
                self.assertEqual(t["status"], "todo")
                self.assertIn("reopened_by_note", [x["type"] for x in t["log"]])
                self.assertEqual(self.e.take("/Leader", a)["status"], "doing")
                self.assertEqual(self.e.done("/Leader", a, "봤다")["result"], "봤다")  # 꺼낸 뒤엔 본 것으로 친다

    def test_cancelled_not_reopened(self):
        self.e.cancel("@outer", self.a)
        self.e.note("@outer", self.a, "됐어")
        self.assertEqual(self.e.store.ticket(self.a)["status"], "cancelled")

    def test_blocked_todo_woken_once(self):
        self.e.take("/Leader", self.a)
        self.e.send("/Leader", "/DV", "build", {}, blocks=self.a)
        self.assertIsNone(self.e.next("/Leader"))
        self.e.note("/Leader", self.a, "기다리는 중")
        self.assertIsNone(self.e.next("/Leader"))  # 주인 note로는 깨우지 않는다
        self.e.note("@outer", self.a, "급해")
        self.assertEqual(self.e.next("/Leader")["id"], self.a)
        t = self.e.take("/Leader", self.a)
        self.assertEqual(t["status"], "doing")
        self.assertEqual(len(self.e.store.open_blockers(self.a)), 1)  # 블로커는 그대로


if __name__ == "__main__":
    unittest.main()
