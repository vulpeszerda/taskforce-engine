"""issue #384 — 티켓 pause·edit·resume(INTERFACE 4-3): 하위 티켓까지 멈추고, 고치고, 다시 진행한다."""
import unittest

from taskforce.bridge import Bridge
from taskforce.core import TFError

from helpers import module, project


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision"]), ("ST", ["record"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])
        # Leader → ST 티켓 T, ST가 꺼내 DV에 하위 티켓 B를 맡기고 T의 블로커로 건다
        self.t = self.e.send("/Leader", "/ST", "record", "옛 지시", title="옛 제목")
        self.e.take("/ST", self.t)
        self.b = self.e.send("/ST", "/DV", "build", "하위 일", title="하위", blocks=self.t)

    def status(self, tid):
        return self.e.store.ticket(tid)["status"]


class Pause(Base):
    def test_pauses_ticket_and_sub_tickets(self):
        r = self.e.pause_ticket("/Leader", self.t, "지시가 틀림")
        self.assertEqual(r["paused_sub_tickets"], [self.b])
        self.assertEqual((self.status(self.t), self.status(self.b)), ("paused", "paused"))
        self.assertEqual(self.e.store.ticket_full(self.b)["log"][-1]["data"]["parent"], self.t)
        self.assertIsNone(self.e.next("/DV"))  # 멈춘 티켓은 꺼내지지 않는다

    def test_permissions(self):
        with self.assertRaisesRegex(TFError, "보낸 쪽"):
            self.e.pause_ticket("/DV", self.t)  # 주인도 받은 쪽도 아닌 남
        with self.assertRaisesRegex(TFError, "보낸 쪽"):
            self.e.pause_ticket("/ST", self.t)  # 받은 쪽(주인)은 멈출 수 없다 — drop을 쓴다
        self.e.pause_ticket("@outer", self.t)  # 사람(그 위)은 된다
        with self.assertRaisesRegex(TFError, "멈출 수 없어요"):
            self.e.pause_ticket("/Leader", self.t)

    def test_running_owner_stops_at_next_call(self):
        self.e.take("/DV", self.b)
        self.e.pause_ticket("/Leader", self.t)
        self.assertIsNone(self.e.store.ticket(self.b)["run_id"])
        for call in (lambda: self.e.progress("/DV", self.b, "하는 중"), lambda: self.e.done("/DV", self.b, "끝"),
                     lambda: self.e.drop("/DV", self.b, "못 함"),
                     lambda: self.e.send("/DV", "/ST", "record", "x", title="x", blocks=self.b)):
            with self.assertRaisesRegex(TFError, "멈췄어요"):
                call()
        self.e.note("/DV", self.b, "여기까지 함")  # 한 일은 남길 수 있다

    def test_others_blockers_are_not_paused(self):
        x = self.e.send("/Leader", "/DV", "build", "남의 일", title="남의 일")
        self.e.unblock("/ST", self.t, self.b)
        self.e.take("/ST", self.t)
        self.e.block("/ST", self.t, x)
        self.assertEqual(self.e.pause_ticket("/Leader", self.t)["paused_sub_tickets"], [])
        self.assertEqual(self.status(x), "todo")

    def test_cancel_paused(self):
        self.e.pause_ticket("/Leader", self.t)
        self.assertEqual(self.e.cancel("/Leader", self.t, "그만")["status"], "cancelled")


class EditResume(Base):
    def test_edit_keeps_before_and_resume_wakes_owner(self):
        self.e.take("/DV", self.b)
        with self.assertRaisesRegex(TFError, "pause"):
            self.e.edit("/ST", self.b, body="새 하위 일")  # DV가 doing — 먼저 멈춘다
        self.e.pause_ticket("/Leader", self.t)
        full = self.e.edit("/Leader", self.t, title="새 제목", body="새 지시")
        self.assertEqual((full["title"], full["body"]), ("새 제목", "새 지시"))
        self.assertEqual(full["log"][-1]["data"]["before"], {"title": "옛 제목", "body": "옛 지시"})
        self.assertIn("옛 지시", full["thread"][-1]["text"])
        r = self.e.resume_ticket("/Leader", self.t)
        self.assertEqual((r["status"], r["paused_sub_tickets"]), ("todo", [self.b]))
        self.assertEqual(self.status(self.b), "paused")  # 하위 티켓은 주인이 고친 뒤 다시 진행
        self.assertEqual(self.e.next("/ST")["id"], self.t)  # 멈춘 블로커가 남아도 한 번 깨운다
        self.e.take("/ST", self.t)
        self.e.edit("/ST", self.b, body="고친 하위 일")  # 하위 티켓의 보낸 쪽 = 주인
        self.e.resume_ticket("/ST", self.b)
        self.assertEqual(self.e.next("/DV")["id"], self.b)

    def test_resume_only_paused_and_edit_needs_fields(self):
        with self.assertRaisesRegex(TFError, "멈춰 있지 않아요"):
            self.e.resume_ticket("/Leader", self.t)
        with self.assertRaisesRegex(TFError, "고칠 칸"):
            self.e.edit("/ST", self.b)

    def test_amend_is_gone(self):
        self.assertFalse(hasattr(self.e, "amend"))


class FakeOuter:
    def __init__(self, t):
        self.t = t

    def call(self, op, **kw):
        assert op == "get"
        return self.t


class Mirror(unittest.TestCase):
    """바깥 T가 멈추면 안쪽 거울 T′도, 다시 진행되면 고친 글을 옮겨 T′도(INTERFACE 8-1)."""

    def test_pause_and_resume_pass_inward(self):
        _, inner = project()
        d = inner.project
        inner.register(module(d, "Leader", ["directive"])[1])
        tp = inner.send("@outer", "/Leader", "directive", "옛 지시", title="옛", mirror_of="X-1")
        outer = {"id": "X-1", "status": "paused", "log": [], "title": "옛", "body": "옛 지시",
                 "data": inner.store.ticket_full(tp)["data"], "priority": "P2"}
        b = Bridge(FakeOuter(outer), inner, {})
        b.pass_cancels()
        self.assertEqual(inner.store.ticket(tp)["status"], "paused")
        outer.update(status="todo", body="새 지시")
        b.pass_cancels()
        t = inner.store.ticket_full(tp)
        self.assertEqual((t["status"], t["body"]), ("todo", "새 지시"))


if __name__ == "__main__":
    unittest.main()
