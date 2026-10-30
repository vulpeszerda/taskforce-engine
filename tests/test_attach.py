"""첨부 참조 형식 — 경로는 CLI가 올려서 sha256 참조로, 엔진은 sha256 참조만 받는다 (issue #93)."""
import base64
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from taskforce import cli
from taskforce.core import TFError

from helpers import module, project


class EngineAttachRefs(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive"])[1])
        self.e.register(module(self.dir, "ST", ["record"])[1])

    def test_sha256_ref_accepted(self):
        ref = self.e.attach_put("/Leader", b"x")
        tid = self.e.send("/Leader", "/ST", "record", {}, attachments=[ref])
        self.assertEqual([a["hash"] for a in self.e.store.ticket_full(tid)["attachments"]], [ref])

    def test_path_rejected_even_if_file_exists(self):
        p = os.path.join(self.dir, "a.txt")
        with open(p, "w") as f:
            f.write("x")
        with self.assertRaisesRegex(TFError, "sha256"):
            self.e.send("/Leader", "/ST", "record", {}, attachments=[p])
        with self.assertRaisesRegex(TFError, "sha256"):
            self.e.send("/Leader", "/ST", "record", {}, attachments=["a.txt"])

    def test_unknown_hash_rejected(self):
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.send("/Leader", "/ST", "record", {}, attachments=["sha256:" + "0" * 64])

    def test_done_checks_too(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        self.e.next("/ST")
        self.e.take("/ST", tid)
        with self.assertRaisesRegex(TFError, "sha256"):
            self.e.done("/ST", tid, "ok", attachments=["/etc/hosts"])
        self.e.done("/ST", tid, "ok", attachments=[self.e.attach_put("/ST", b"r")])

    def test_amend_checks_too(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "sha256"):
            self.e.amend("/Leader", tid, attachments=["/etc/hosts"])


class FakeClient:
    def __init__(self, e, actor):
        self.e, self.actor = e, actor

    def call(self, op, **kw):
        if op == "attach_put":
            return self.e.attach_put(self.actor, base64.b64decode(kw["data"]))
        if op == "send":
            return self.e.send(self.actor, kw["to"], kw["kind"], kw["body"], attachments=kw["attachments"])
        if op == "similar":
            return self.e.similar(self.actor, kw["id"])
        raise AssertionError(op)


class CliAttach(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive"])[1])
        self.e.register(module(self.dir, "ST", ["record"])[1])
        self.cwd = tempfile.mkdtemp()
        with open(os.path.join(self.cwd, "memo.md"), "w") as f:
            f.write("memo")

    def _send(self, attach):
        fake = FakeClient(self.e, "/Leader")
        old = os.getcwd()
        os.chdir(self.cwd)
        try:
            with mock.patch.object(cli, "Client", lambda: fake), \
                    contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                rc = cli.tf_main(["send", "/ST", "record", "{}", "--attach", attach])
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()

    def _last_attachments(self):
        tid = self.e.store.db.execute("SELECT id FROM tickets ORDER BY created_at DESC LIMIT 1").fetchone()[0]
        return [a["hash"] for a in self.e.store.ticket_full(tid)["attachments"]]

    def test_relative_and_absolute_paths_become_hash(self):
        want = self.e.attach_put("/Leader", b"memo")
        for path in ("memo.md", os.path.join(self.cwd, "memo.md")):
            rc, _, err = self._send(path)
            self.assertEqual(rc, 0, err)
            self.assertEqual(self._last_attachments(), [want])

    def test_missing_file_rejected(self):
        rc, _, err = self._send("nope.md")
        self.assertEqual(rc, 2)
        self.assertIn("파일이 없고", err)


if __name__ == "__main__":
    unittest.main()
