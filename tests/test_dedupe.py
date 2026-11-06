"""issue #180 — tf send(dedupe)는 같은 trace·받는 주소·kind·근거의 열린 티켓이 있으면 새로 만들지 않고 그 ID를 돌려준다."""
import contextlib
import io
import unittest
from unittest import mock

from taskforce import cli
from taskforce.client import APIError

from helpers import module, project


class Dedupe(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision"]), ("DV", ["build", "ops"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def send(self, kind="ops", data=None, refs=None, **kw):
        return self.e.send("/Leader", "/DV", kind, data or {}, refs=refs, trace="L:LEADER-1", **kw)

    def test_same_basis_open_returns_existing(self):
        a = self.send(data={"approval": "T-1"})
        self.assertEqual(self.send(data={"approval": "T-1"}, dedupe=True), {"id": a, "existing": True})
        self.assertEqual(self.e.store.db.execute("SELECT COUNT(*) FROM tickets WHERE to_addr='/DV'").fetchone()[0], 1)
        self.assertTrue(any(ev["type"] == "ticket.deduped" and ev["ticket"] == a for ev in self.e.observe("/Leader")))

    def test_new_when_basis_kind_or_status_differs(self):
        x = self.e.send("/Leader", "/DV", "build", {})
        a = self.send(data={"approval": "T-1"}, refs=[x])
        for kw in ({"data": {"approval": "T-2"}}, {"kind": "build", "data": {"approval": "T-1"}}, {}):
            r = self.send(dedupe=True, **kw)  # 근거가 다르거나 없거나, kind가 다르면 새로
            self.assertFalse(r["existing"])
            self.assertNotEqual(r["id"], a)
        self.assertFalse(self.send(refs=[x], dedupe=True)["existing"])  # refs가 겹쳐도 제목이 다르면 새로(issue #304)
        self.e.take("/DV", a)
        self.e.done("/DV", a, "끝")
        self.assertFalse(self.send(data={"approval": "T-1"}, dedupe=True)["existing"])  # 끝난 티켓은 막지 않는다

    def test_same_basis_different_title_is_new(self):  # issue #304 — 같은 trace·refs라도 다른 일
        x = self.e.send("/Leader", "/DV", "build", {})
        def send(title, **kw):
            return self.e.send("/Leader", "/DV", "ops", "본문", refs=[x], trace="L:LEADER-1", title=title, **kw)
        a = send("LAN IP 조사")
        r = send("대시보드 화면 고치기", dedupe=True)
        self.assertFalse(r["existing"])
        self.assertNotEqual(r["id"], a)
        self.assertEqual(send("LAN  IP 조사 ", dedupe=True), {"id": a, "existing": True})  # 같은 제목·같은 refs면 같은 일

    def test_without_dedupe_still_creates(self):
        a = self.send(data={"approval": "T-1"})
        b = self.send(data={"approval": "T-1"})
        self.assertIsInstance(b, str)
        self.assertNotEqual(a, b)

    def test_blocks_waits_on_existing(self):
        lead = self.e.send("/Leader", "/Leader", "directive", {})
        self.e.take("/Leader", lead)
        trace = self.e.store.ticket(lead)["trace"]
        a = self.e.send("/Leader", "/DV", "ops", {"approval": "T-1"}, trace=trace)
        r = self.e.send("/Leader", "/DV", "ops", {"approval": "T-1"}, blocks=lead, dedupe=True)
        self.assertEqual(r, {"id": a, "existing": True})
        self.assertEqual(self.e.store.open_blockers(lead), [a])
        self.assertEqual(self.e.store.ticket(lead)["status"], "todo")


class FakeClient:
    calls = []
    reply = None

    def call(self, op, **kw):
        FakeClient.calls.append((op, kw))
        if op == "send":
            r = FakeClient.reply
            if isinstance(r, Exception) and "dedupe" in kw:
                raise r
            return "DV-2" if isinstance(r, Exception) else r
        return []


class CLI(unittest.TestCase):
    def run_tf(self, reply, *extra):
        FakeClient.calls, FakeClient.reply = [], reply
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "Client", FakeClient), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = cli.tf_main(["send", "/DV", "ops", "--title", "t", "--body", "b", *extra])
        return rc, out.getvalue().strip(), err.getvalue()

    def test_existing_prints_id_and_notice(self):
        rc, out, err = self.run_tf({"id": "DV-1", "existing": True}, "--blocks", "LEADER-1")
        self.assertEqual((rc, out), (0, '"DV-1"'))
        self.assertIn("새로 만들지 않았어요", err)
        self.assertIn("LEADER-1의 블로커", err)
        self.assertEqual([op for op, _ in FakeClient.calls], ["send"])  # similar는 묻지 않는다

    def test_created_and_allow_duplicate(self):
        rc, out, err = self.run_tf({"id": "DV-2", "existing": False})
        self.assertEqual((rc, out, FakeClient.calls[0][1]["dedupe"]), (0, '"DV-2"', True))
        self.assertNotIn("새로 만들지", err)
        self.run_tf({"id": "DV-2", "existing": False}, "--allow-duplicate")
        self.assertIs(FakeClient.calls[0][1]["dedupe"], False)

    def test_old_daemon_falls_back(self):
        rc, out, err = self.run_tf(APIError("send에 없는 인자: ['dedupe']"))
        self.assertEqual((rc, out), (0, '"DV-2"'))
        self.assertEqual([("dedupe" in kw) for op, kw in FakeClient.calls if op == "send"], [True, False])


if __name__ == "__main__":
    unittest.main()
