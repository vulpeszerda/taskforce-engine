"""보낸 쪽이 만들 때 거는 순서(tf send --after, issue #281) — 앞 티켓이 done이면 뒤 티켓이 시작하고,
dropped·cancelled면 뒤 티켓을 취소해 그 티켓을 기다리던 보낸 쪽을 깨운다."""
import unittest

from helpers import module, project
from taskforce.core import TFError


class After(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["report", "directive"])[1])
        self.e.register(module(self.dir, "AR", ["design"])[1])
        self.e.register(module(self.dir, "DV", ["build"])[1])
        # Leader가 지시 D를 받아 A(설계) → B(구현)를 한 번에 걸고, D는 마지막 단계 B만 기다린다
        self.d = self.e.send("@up", "/Leader", "directive", title="지시", body="설계하고 구현해 줘")
        self.e.take("/Leader", self.d)
        self.a = self.e.send("/Leader", "/AR", "design", title="설계", body="설계해 줘")
        self.b = self.e.send("/Leader", "/DV", "build", title="구현", body="설계대로 구현해 줘",
                             after=[self.a], blocks=self.d)

    def test_done_starts_next_with_result(self):
        self.assertIsNone(self.e.next("/DV"))  # A가 끝나기 전엔 돌지 않는다
        self.e.take("/AR", self.a)
        self.e.done("/AR", self.a, "설계 끝: 표 두 개")
        t = self.e.next("/DV")
        self.assertEqual(t["id"], self.b)
        got = [x for x in t["log"] if x["type"] == "blocker_resolved"]
        self.assertEqual(got[0]["data"]["blocker"], self.a)
        self.assertEqual(got[0]["data"]["result"], "설계 끝: 표 두 개")
        self.assertIsNone(self.e.next("/Leader"))  # Leader는 중간에 깨어나지 않는다

    def test_dropped_cancels_next_and_wakes_sender(self):
        self.e.take("/AR", self.a)
        self.e.drop("/AR", self.a, "요구가 모순이라 설계 못 함")
        self.assertEqual(self.e.store.ticket(self.b)["status"], "cancelled")
        self.assertIsNone(self.e.next("/DV"))
        self.assertEqual(self.e.next("/Leader")["id"], self.d)  # B를 기다리던 지시가 깨어난다
        self.assertIn("요구가 모순", self.e.store.ticket(self.b)["result"])

    def test_chain_cancels_in_order(self):
        c = self.e.send("/Leader", "/AR", "design", title="확인", body="구현을 확인해 줘", after=[self.b])
        self.e.cancel("/Leader", self.a, "지시 철회")
        self.assertEqual(self.e.store.ticket(self.b)["status"], "cancelled")
        self.assertEqual(self.e.store.ticket(c)["status"], "cancelled")

    def test_waits_for_all(self):
        a2 = self.e.send("/Leader", "/AR", "design", title="설계 2", body="다른 설계")
        b2 = self.e.send("/Leader", "/DV", "build", title="합쳐 구현", body="둘 다 보고 구현", after=[self.a, a2])
        for x in (self.a, a2):
            self.assertNotEqual((self.e.next("/DV") or {}).get("id"), b2)
            self.e.take("/AR", x)
            self.e.done("/AR", x, "끝")
        self.assertIn(b2, [r["id"] for r in self.e.store.db.execute(
            "SELECT t.id FROM tickets t WHERE " + self.e.READY, self.e._ready_args("/DV"))])

    def test_already_done_starts_now(self):
        self.e.take("/AR", self.a)
        self.e.done("/AR", self.a, "설계 끝")
        b2 = self.e.send("/Leader", "/DV", "build", title="늦게 건 구현", body="구현", after=[self.a])
        t = self.e.store.ticket_full(b2)
        self.assertEqual(self.e.store.open_blockers(b2), [])
        self.assertEqual([x["data"]["result"] for x in t["log"] if x["type"] == "blocker_resolved"], ["설계 끝"])

    def test_already_dropped_rejected(self):
        self.e.take("/AR", self.a)
        self.e.drop("/AR", self.a, "못 함")
        with self.assertRaises(TFError):
            self.e.send("/Leader", "/DV", "build", title="구현", body="구현", after=[self.a])

    def test_only_at_creation(self):
        # 남의 티켓에 나중에 거는 것은 지금처럼 거절된다
        a2 = self.e.send("/Leader", "/AR", "design", title="설계 2", body="다른 설계")
        with self.assertRaises(TFError):
            self.e.block("/Leader", self.b, a2)

    def test_with_close_on_done_leader_never_wakes(self):
        # #280과 함께: 지시 → A → B → 지시가 B 결과로 닫힘. Leader는 처음 한 번만 돈다
        d = self.e.send("@up", "/Leader", "directive", title="지시 2", body="설계하고 구현해 줘")
        self.e.take("/Leader", d)
        a = self.e.send("/Leader", "/AR", "design", title="설계", body="설계", run=None)
        b = self.e.send("/Leader", "/DV", "build", title="구현", body="구현", after=[a], blocks=d, close_on_done=True)
        self.e.take("/AR", a)
        self.e.done("/AR", a, "설계 끝")
        self.e.take("/DV", b)
        self.e.done("/DV", b, "구현 끝")
        self.assertEqual(self.e.store.ticket(d)["status"], "done")
        self.assertIn("구현 끝", self.e.store.ticket(d)["result"])

    def test_fyi_rejected(self):
        with self.assertRaises(TFError):
            self.e.send("/Leader", "/DV", "build", title="구현", body="구현", after=[self.a], fyi=True)


if __name__ == "__main__":
    unittest.main()
