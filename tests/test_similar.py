"""issue #174 — tf send가 같은 trace·받는 주소·kind로 앞서 나간 티켓(열림·최근 끝남)을 경고로 알린다(막지 않음)."""
import contextlib
import io
import unittest
from unittest import mock

from taskforce import cli
from taskforce.client import APIError
from taskforce.core import SIMILAR_WINDOW, TFError

from helpers import module, project


class Similar(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision"]), ("DV", ["build", "ops"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def send(self, kind="ops", data=None, refs=None):
        return self.e.send("/Leader", "/DV", kind, data or {}, refs=refs, trace="L:LEADER-1")

    def test_same_trace_to_kind(self):
        a = self.send(data={"approval": "T-1"})
        self.assertEqual(self.e.similar("/Leader", a), [])
        b = self.send(data={"approval": "T-1"})
        c = self.send(kind="build")  # kind가 다르면 겹침 아님
        self.assertEqual(self.e.similar("/Leader", b),
                         [{"id": a, "status": "todo", "from": "/Leader", "same_basis": True}])
        self.assertEqual(self.e.similar("/Leader", c), [])
        other = self.e.send("/Leader", "/DV", "ops", {"approval": "T-1"})  # 새 trace
        self.assertEqual(self.e.similar("/Leader", other), [])

    def test_same_basis_only_when_approval_or_refs_overlap(self):
        x = self.e.send("/Leader", "/DV", "build", {})
        a = self.send(data={"approval": "T-1"})
        b = self.send(data={"approval": "T-2"}, refs=[x])
        c = self.send(data={"approval": "T-2"})
        self.assertEqual([(s["id"], s["same_basis"]) for s in self.e.similar("/Leader", c)], [(a, False), (b, True)])
        d = self.send(refs=[x])
        self.assertEqual([(s["id"], s["same_basis"]) for s in self.e.similar("/Leader", d)],
                         [(a, False), (b, True), (c, False)])

    def test_recently_done_then_window(self):
        a = self.send()
        self.e.take("/DV", a)
        self.e.done("/DV", a, "끝")
        b = self.send()
        self.assertEqual([s["id"] for s in self.e.similar("/Leader", b)], [a])
        now = self.e.clock()
        with mock.patch.object(self.e, "clock", lambda: now + SIMILAR_WINDOW + 1):
            self.assertEqual(self.e.similar("/Leader", b), [])

    def test_only_parties_can_ask(self):
        b = self.send()
        with self.assertRaises(TFError):
            self.e.similar("/LN", b)  # ST는 층의 티켓을 읽으므로(issue #559) 관계없는 모듈로 본다


class FakeClient:
    similar = []

    def call(self, op, **kw):
        if op == "send":
            return "DV-2"
        if isinstance(FakeClient.similar, Exception):
            raise FakeClient.similar
        return FakeClient.similar


class CLI(unittest.TestCase):
    def run_tf(self, similar):
        FakeClient.similar = similar
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "Client", FakeClient), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = cli.tf_main(["send", "/DV", "ops", "--title", "t", "--body", "b"])
        return rc, out.getvalue(), err.getvalue()

    def test_warns_on_stderr_and_keeps_id(self):
        rc, out, err = self.run_tf([{"id": "DV-1", "status": "doing", "from": "/Leader", "same_basis": True}])
        self.assertEqual((rc, out.strip()), (0, '"DV-2"'))
        self.assertIn("DV-1(doing, /Leader) · 같은 근거", err)

    def test_quiet_without_similar_or_old_daemon(self):
        for s in ([], APIError("모르는 연산이에요: similar")):
            rc, out, err = self.run_tf(s)
            self.assertEqual((rc, out.strip()), (0, '"DV-2"'))
            self.assertNotIn("경고", err)


if __name__ == "__main__":
    unittest.main()
