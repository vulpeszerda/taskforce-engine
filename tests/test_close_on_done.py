"""블로커가 done이면 그 결과로 기다리던 티켓을 닫는다(issue #280)."""
import unittest

from taskforce.core import TFError

from helpers import module, project


class CloseOnDone(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report"]), ("DV", ["build"]), ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.a = self.e.send("@outer", "/Leader", "directive", {"text": "고쳐 줘"})
        self.e.take("/Leader", self.a)

    def test_done_closes_waiter(self):
        r = self.e.send("/Leader", "/DV", "build", {}, blocks=self.a, close_on_done=True)
        self.e.take("/DV", r)
        ref = self.e.attach_put("/DV", b"shot")
        self.e.done("/DV", r, "고쳤다", attachments=[ref])
        t = self.e.store.ticket_full(self.a)
        self.assertEqual(t["status"], "done")
        self.assertEqual(t["result"], f"{r} 결과:\n고쳤다")
        self.assertIn(ref, [x["hash"] for x in t["attachments"]])
        self.assertIsNone(self.e.next("/Leader"))  # 깨우지 않는다

    def test_dropped_wakes(self):
        r = self.e.send("/Leader", "/DV", "build", {}, blocks=self.a, close_on_done=True)
        self.e.take("/DV", r); self.e.drop("/DV", r, "못 함")
        self.assertEqual(self.e.store.ticket(self.a)["status"], "todo")
        self.assertEqual(self.e.next("/Leader")["id"], self.a)

    def test_other_blocker_left_wakes_later(self):
        r = self.e.send("/Leader", "/DV", "build", {}, blocks=self.a, close_on_done=True)
        s = self.e.send("/Leader", "/ST", "recall", {}, blocks=self.a)
        self.e.take("/DV", r); self.e.done("/DV", r, "고쳤다")
        self.assertEqual(self.e.store.ticket(self.a)["status"], "todo")
        self.e.take("/ST", s); self.e.done("/ST", s, "찾았다")
        self.assertEqual(self.e.store.ticket(self.a)["status"], "todo")  # 표시 안 한 블로커로는 닫지 않는다
        self.assertEqual(self.e.next("/Leader")["id"], self.a)

    def test_block_command(self):
        r = self.e.send("/Leader", "/DV", "build", {})
        self.e.block("/Leader", self.a, r, close_on_done=True)
        self.e.take("/DV", r); self.e.done("/DV", r, "고쳤다")
        self.assertEqual(self.e.store.ticket(self.a)["status"], "done")

    def test_request_note_after_take_wakes(self):  # issue #294 — 꺼낸 뒤 덧붙인 지시는 묻지 않는다
        a = self.e.send("@outer", "/Leader", "directive", {"text": "탭바 옮겨 줘"})
        self.e.note("@outer", a, "먼저 읽은 지시")
        self.e.take("/Leader", a)
        self.e.note("/Leader", a, "DV에 넘김")  # 주인 note는 상관없다
        r = self.e.send("/Leader", "/DV", "build", {}, blocks=a, close_on_done=True)
        self.e.note("@outer", a, "스낵바도 같이")
        self.e.take("/DV", r); self.e.done("/DV", r, "탭바만 옮겼다")
        self.assertEqual(self.e.store.ticket(a)["status"], "todo")
        self.assertEqual(self.e.take("/Leader", a)["status"], "doing")

    def test_request_note_shown_before_block_closes(self):  # issue #302 — 블로커 걸기 전에 보여 준 note는 본 것으로 친다
        a = self.e.send("@outer", "/Leader", "directive", {"text": "탭바 옮겨 줘"})
        self.e.take("/Leader", a)
        self.e.note("@outer", a, "스낵바도 같이")
        with self.assertRaisesRegex(TFError, "스낵바도 같이"):
            self.e.send("/Leader", "/DV", "build", {}, blocks=a, close_on_done=True)
        r = self.e.send("/Leader", "/DV", "build", {"text": "탭바·스낵바"}, blocks=a, close_on_done=True)
        self.e.take("/DV", r); self.e.done("/DV", r, "둘 다 옮겼다")
        self.assertEqual(self.e.store.ticket(a)["status"], "done")

    def test_request_note_before_take_still_closes(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "탭바 옮겨 줘"})
        self.e.note("@outer", a, "스낵바도 같이")
        self.e.take("/Leader", a)
        r = self.e.send("/Leader", "/DV", "build", {}, blocks=a, close_on_done=True)
        self.e.take("/DV", r); self.e.done("/DV", r, "둘 다 옮겼다")
        self.assertEqual(self.e.store.ticket(a)["status"], "done")

    def test_needs_blocks(self):
        with self.assertRaisesRegex(TFError, "--blocks"):
            self.e.send("/Leader", "/DV", "build", {}, close_on_done=True)


if __name__ == "__main__":
    unittest.main()
