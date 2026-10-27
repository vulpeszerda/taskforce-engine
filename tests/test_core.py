"""엔진 핵심 규칙 — INTERFACE.md(taskforce/1)의 각 절을 그대로 검증한다."""
import unittest

from taskforce.core import TFError

from helpers import module, project


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]),
                         ("AU", ["audit-request"]), ("ST", ["record", "recall"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])


class AddressRules(Base):
    def test_up_only_leader(self):
        with self.assertRaisesRegex(TFError, "Leader만"):
            self.e.send("/ST", "@up", "decision", {})
        self.assertTrue(self.e.send("/Leader", "@up", "decision", {}))

    def test_up_au_only_au(self):
        with self.assertRaisesRegex(TFError, "AU만"):
            self.e.send("/Leader", "@up:AU", "report", {})
        self.assertTrue(self.e.send("/AU", "@up:AU", "report", {}))

    def test_outside_only_to_leader(self):
        with self.assertRaisesRegex(TFError, "Leader에게만"):
            self.e.send("@outer", "/ST", "recall", {})
        self.assertTrue(self.e.send("@outer", "/Leader", "directive", {"text": "hi"}))

    def test_unknown_address_and_kind(self):
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.send("/Leader", "/Nope", "recall", {})
        with self.assertRaisesRegex(TFError, "받지 않아요"):
            self.e.send("/Leader", "/ST", "build", {})

    def test_everyone_accepts_improve(self):
        self.assertTrue(self.e.send("/AU", "/ST", "improve", {"observation": "x", "suggestion": "y"}))

    def test_up_kinds(self):
        with self.assertRaisesRegex(TFError, "바깥으로는"):
            self.e.send("/Leader", "@up", "recall", {})

    def test_schema(self):
        self.e.register(module(self.dir, "LN", ["signal"], schemas={
            "signal": '{"type":"object","required":["subject"],"properties":{"subject":{"type":"string"}}}'})[1])
        with self.assertRaisesRegex(TFError, "필수"):
            self.e.send("/Leader", "/LN", "signal", {})
        self.assertTrue(self.e.send("/Leader", "/LN", "signal", {"subject": "T-1"}))

    def test_rejections_are_observed(self):
        try:
            self.e.send("/ST", "@up", "decision", {})
        except TFError:
            pass
        with open(self.e.events_path) as f:
            self.assertIn("ticket.rejected", f.read())


class Queues(Base):
    def test_self_goes_to_backlog_others_to_inbox(self):
        a = self.e.send("/ST", "@self", "record", {})
        b = self.e.send("/Leader", "/ST", "record", {})
        self.assertEqual(self.e.store.ticket(a)["queue"], "backlog")
        self.assertEqual(self.e.store.ticket(b)["queue"], "inbox")

    def test_next_order(self):
        low = self.e.send("/Leader", "/ST", "record", {}, priority="P3")
        back = self.e.send("/ST", "@self", "record", {}, priority="P1")
        inbox = self.e.send("/Leader", "/ST", "record", {}, priority="P1")
        self.assertEqual(self.e.next("/ST")["id"], inbox)  # 같은 급이면 inbox 먼저
        self.e.take("/ST", inbox); self.e.done("/ST", inbox, "ok")
        self.assertEqual(self.e.next("/ST")["id"], back)
        self.e.take("/ST", back); self.e.done("/ST", back, "ok")
        self.assertEqual(self.e.next("/ST")["id"], low)

    def test_only_owner_can_take(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "주인"):
            self.e.take("/DV", t)


class Blockers(Base):
    def test_blocker_flow_and_result_copy(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        self.e.take("/Leader", a)
        r1 = self.e.send("/Leader", "/ST", "recall", {"query": "q1"}, blocks=a)
        r2 = self.e.send("/Leader", "/DV", "build", {}, blocks=a)
        self.assertEqual(self.e.store.ticket(a)["status"], "todo")  # 블로커를 걸면 내려놓음
        self.assertEqual(self.e.store.ticket(r1)["priority"], self.e.store.ticket(a)["priority"])  # 우선순위 상속
        self.assertEqual(self.e.store.ticket(r1)["trace"], self.e.store.ticket(a)["trace"])
        self.assertIsNone(self.e.next("/Leader"))
        self.e.take("/ST", r1); self.e.done("/ST", r1, "팩 결과")
        self.assertIsNone(self.e.next("/Leader"))  # 전부 끝나야 꺼냄
        self.e.take("/DV", r2); self.e.drop("/DV", r2, "못 함")  # 실패도 해소
        n = self.e.next("/Leader")
        self.assertEqual(n["id"], a)
        logs = [(l["type"], l["data"]["blocker"], l["data"]["outcome"]) for l in n["log"]]
        self.assertIn(("blocker_resolved", r1, "done"), logs)
        self.assertIn(("blocker_resolved", r2, "dropped"), logs)
        self.assertEqual(n["log"][0]["data"]["result"], "팩 결과")

    def test_block_only_own_ticket(self):
        a = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "내 티켓"):
            self.e.send("/DV", "/ST", "recall", {}, blocks=a)


class StaleTickets(Base):
    def test_supersede_moves_blockers(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "x"})
        r = self.e.send("/Leader", "/ST", "recall", {"query": "old"}, blocks=a)
        new = self.e.supersede("/Leader", r, body={"query": "new"})
        self.assertEqual(self.e.store.ticket(r)["status"], "cancelled")
        self.assertEqual(self.e.store.ticket(r)["superseded_by"], new)
        self.assertEqual(self.e.store.open_blockers(a), [new])

    def test_refs_premise_changed(self):
        base = self.e.send("/Leader", "/DV", "build", {})
        dep = self.e.send("/Leader", "/ST", "record", {}, refs=[base])
        self.e.cancel("/Leader", base, "방향 바뀜")
        self.assertIn("premise_changed", [l["type"] for l in self.e.store.ticket_full(dep)["log"]])

    def test_cancel_doing_is_a_request(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        self.e.cancel("/Leader", t, "그만")
        full = self.e.store.ticket_full(t)
        self.assertEqual(full["status"], "doing")
        self.assertEqual(full["log"][-1]["type"], "cancel_request")

    def test_amend_permissions(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "보낸 쪽"):
            self.e.amend("/DV", t, priority="P1")
        self.e.amend("/Leader", t, priority="P1")
        self.assertEqual(self.e.store.ticket(t)["priority"], "P1")


class Time(Base):
    def test_deadline_wakes_waiter_once(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "x"})
        self.e.send("/Leader", "/ST", "recall", {}, blocks=a, deadline=self.e.clock() - 1)
        self.assertIsNone(self.e.next("/Leader"))
        self.e.tick_time(1)
        self.assertEqual(self.e.next("/Leader")["id"], a)
        self.e.take("/Leader", a)
        self.assertIn("deadline_passed", [l["type"] for l in self.e.store.ticket_full(a)["log"]])

    def test_aging(self):
        t = self.e.send("/Leader", "/ST", "record", {}, priority="P3")
        self.e.tick_time(self.e.cfg["aging"] + 1)
        self.assertEqual(self.e.store.ticket(t)["priority"], "P2")

    def test_timer(self):
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1s")])[1])
        self.e.store.db.execute("UPDATE timers SET next_at=0")
        self.e.tick_time(1)
        n = self.e.next("/LN")
        self.assertEqual((n["kind"], n["from_addr"], n["queue"]), ("learn", "@timer", "backlog"))


class AuditFindings(Base):
    def test_timer_kind_only_from_timer(self):  # issue #12
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1d")])[1])
        with self.assertRaisesRegex(TFError, "@timer만"):
            self.e.send("/Leader", "/LN", "learn", {})

    def test_au_can_read_tickets_and_events(self):  # issue #13
        t = self.e.send("/Leader", "/ST", "record", {})
        self.assertEqual(self.e.get("/AU", t)["id"], t)
        with self.assertRaisesRegex(TFError, "볼 수 없어요"):
            self.e.get("/DV", t)
        ev = self.e.observe("/AU", type_prefix="ticket.created")
        self.assertTrue(any(x.get("ticket") == t for x in ev))
        with self.assertRaisesRegex(TFError, "Leader·AU만"):
            self.e.observe("/ST")


class Human(Base):
    def test_human_answers_unblock(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "결정해줘"})
        self.e.take("/Leader", a)
        d = self.e.send("/Leader", "@up", "decision", {"question": "q"}, blocks=a)
        self.assertEqual([x["id"] for x in self.e.queue("@outer")], [d])
        self.e.done("@outer", d, "채택")
        self.assertEqual(self.e.next("/Leader")["id"], a)


if __name__ == "__main__":
    unittest.main()
