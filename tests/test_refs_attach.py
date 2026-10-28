"""issue #94 — tf send의 --refs·--attach 반복이 모두 쌓이고, tf amend로 refs·첨부를 바꾼다."""
import contextlib
import io
import unittest
from unittest import mock

from taskforce import cli
from taskforce.core import TFError

from helpers import module, project


class FakeClient:
    calls = []

    def call(self, op, **kw):
        FakeClient.calls.append((op, kw))
        return {}


class CLI(unittest.TestCase):
    def run_tf(self, *args):
        FakeClient.calls = []
        with mock.patch.object(cli, "Client", FakeClient), contextlib.redirect_stdout(io.StringIO()):
            cli.tf_main(list(args))
        return FakeClient.calls[-1]

    def test_send_repeat_and_comma(self):
        op, kw = self.run_tf("send", "/LN", "signal", "{}", "--refs", "A-1", "--refs", "B-2,C-3",
                             "--attach", "sha256:x", "--attach", "sha256:y")
        self.assertEqual((kw["refs"], kw["attachments"]), (["A-1", "B-2", "C-3"], ["sha256:x", "sha256:y"]))
        op, kw = self.run_tf("send", "/LN", "signal")
        self.assertEqual((kw["refs"], kw["attachments"]), (None, None))

    def test_done_attach_repeat(self):
        op, kw = self.run_tf("done", "T-1", "끝", "--attach", "sha256:x", "--attach", "sha256:y")
        self.assertEqual(kw["attachments"], ["sha256:x", "sha256:y"])

    def test_amend_refs_attach(self):
        op, kw = self.run_tf("amend", "T-1", "--priority", "P1")
        self.assertEqual((op, kw["refs"], kw["attachments"]), ("amend", None, None))  # 안 주면 그대로 둔다
        op, kw = self.run_tf("amend", "T-1", "--refs", "A-1", "--refs", "B-2", "--attach", "sha256:x")
        self.assertEqual((kw["refs"], kw["attachments"]), (["A-1", "B-2"], ["sha256:x"]))
        op, kw = self.run_tf("amend", "T-1", "--refs", "")
        self.assertEqual((kw["refs"], kw["attachments"]), ([], None))  # 빈 값이면 비운다


class Amend(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision"]), ("ST", ["record"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def test_replace_refs_and_attachments(self):
        a = self.e.send("/Leader", "/DV", "build", {})
        b = self.e.send("/Leader", "/DV", "build", {})
        x = self.e.attach_put("/Leader", b"x")
        y = self.e.attach_put("/Leader", b"y")
        t = self.e.send("/Leader", "/ST", "record", {}, refs=[a], attachments=[x])
        full = self.e.amend("/Leader", t, refs=[a, b], attachments=[y])
        self.assertEqual(sorted(full["refs"]), sorted([a, b]))
        self.assertEqual([h["hash"] for h in full["attachments"]], [y])
        full = self.e.amend("/Leader", t, refs=[], attachments=[])
        self.assertEqual((full["refs"], full["attachments"]), ([], []))

    def test_rejects_unknown(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaises(TFError):
            self.e.amend("/Leader", t, refs=["DV-999"])
        with self.assertRaisesRegex(TFError, "첨부"):
            self.e.amend("/Leader", t, attachments=["sha256:" + "0" * 64])

    def test_doing_is_a_request(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        y = self.e.attach_put("/Leader", b"y")
        full = self.e.amend("/Leader", t, attachments=[y])
        self.assertEqual(full["attachments"], [])
        self.assertEqual(full["log"][-1]["data"]["attachments"], [y])


if __name__ == "__main__":
    unittest.main()
