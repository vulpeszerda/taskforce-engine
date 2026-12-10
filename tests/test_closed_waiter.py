"""기다리던 티켓이 이미 닫혔으면 블로커 결과를 주인 모듈에 알림으로 보낸다(issue #514)."""
import unittest

from helpers import module, project


class ClosedWaiter(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.a = self.e.send("@outer", "/Leader", "directive", {"text": "고쳐 줘"})
        self.e.take("/Leader", self.a)
        self.r = self.e.send("/Leader", "/DV", "build", {}, blocks=self.a)

    def _notices(self):
        return [t for t in self.e.store.db.execute(
            "SELECT id FROM tickets WHERE to_addr='/Leader' AND from_addr='@engine'")]

    def test_result_reaches_owner_when_waiter_closed(self):
        self.e.drop("/Leader", self.a, "요청을 먼저 닫음")
        self.e.take("/DV", self.r)
        ref = self.e.attach_put("/DV", b"shot")
        self.e.done("/DV", self.r, "Leader 판단 필요", attachments=[ref])
        rows = self._notices()
        self.assertEqual(len(rows), 1)
        n = self.e.store.ticket_full(rows[0]["id"])
        self.assertEqual((n["kind"], n["status"], n["fyi"]), ("directive", "todo", 1))
        self.assertEqual(n["data"], {"text": "고쳐 줘"})
        self.assertEqual(sorted(n["refs"]), sorted([self.a, self.r]))
        self.assertIn("Leader 판단 필요", n["body"])
        self.assertIn(ref, [x["hash"] for x in n["attachments"]])
        log = [l for l in n["log"] if l["type"] == "blocker_resolved"]
        self.assertEqual(log[0]["data"]["blocker"], self.r)
        self.assertEqual(log[0]["data"]["closed_waiter"], self.a)

    def test_open_waiter_gets_no_notice(self):
        self.e.take("/DV", self.r)
        self.e.done("/DV", self.r, "고쳤다")
        self.assertEqual(self._notices(), [])


if __name__ == "__main__":
    unittest.main()
