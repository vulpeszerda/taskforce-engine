"""스레드 글(note)에 붙는 첨부 (issue #292) — 그 글에만 붙고, 티켓의 양쪽이 열 수 있다."""
import base64
import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from taskforce import cli
from taskforce.core import TFError
from taskforce.sdk.agent_module import thread_view

from helpers import module, project


class NoteAttach(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive"])[1])
        self.e.register(module(self.dir, "ST", ["record"])[1])
        self.e.register(module(self.dir, "AU", ["record"])[1])

    def notes(self, tid):
        return [x for x in self.e.store.thread(tid) if x["type"] == "note"]

    def test_attachment_on_that_note_only(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        ref = self.e.attach_put("/Leader", b"img", "a.png", "image/png")
        self.e.note("/Leader", tid, "사진 보냄", [ref])
        self.e.note("/ST", tid, "봤어요")
        a, b = self.notes(tid)
        self.assertEqual(a["attachments"], [{"hash": ref, "name": "a.png", "size": 3, "mime": "image/png"}])
        self.assertNotIn("attachments", b)
        self.assertEqual(self.e.store.ticket_full(tid)["attachments"], [])
        self.assertEqual(thread_view(self.e.store.ticket_full(tid))["comments"][0]["attachments"][0]["hash"], ref)

    def test_both_sides_can_open_others_cannot(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        ref = self.e.attach_put("@outer", b"doc")
        self.e.note("@outer", tid, "파일", [ref])
        self.assertEqual(self.e.attach_get("/ST", ref), b"doc")
        self.assertEqual(self.e.attach_get("/Leader", ref), b"doc")
        with self.assertRaisesRegex(TFError, "볼 수 없어요"):
            self.e.attach_get("/AU", ref)

    def test_bad_ref_rejected_and_nothing_written(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "sha256"):
            self.e.note("/Leader", tid, "x", ["/etc/hosts"])
        self.assertEqual(self.notes(tid), [])

    def test_prune_keeps_while_ticket_open(self):
        tid = self.e.send("/Leader", "/ST", "record", {})
        ref = self.e.attach_put("/Leader", b"old")
        self.e.note("/Leader", tid, "x", [ref])
        self.assertEqual(self.e._prune_attachments(self.e.clock() + 10), 0)
        self.e.cancel("/Leader", tid, "그만")
        self.assertEqual(self.e._prune_attachments(self.e.clock() + 10), 1)


class FakeClient:
    def __init__(self, e, actor):
        self.e, self.actor = e, actor

    def call(self, op, **kw):
        if op == "attach_put":
            return self.e.attach_put(self.actor, base64.b64decode(kw["data"]), kw.get("name"))
        if op == "note":
            return self.e.note(self.actor, kw["id"], kw["text"], kw["attachments"])
        raise AssertionError(op)


class CliNoteAttach(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive"])[1])
        self.e.register(module(self.dir, "ST", ["record"])[1])
        self.tid = self.e.send("/Leader", "/ST", "record", {})
        self.cwd = tempfile.mkdtemp()
        with open(os.path.join(self.cwd, "memo.md"), "w") as f:
            f.write("memo")

    def run_cli(self, fn, args):
        old = os.getcwd()
        os.chdir(self.cwd)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                rc = fn(args)
        finally:
            os.chdir(old)
        self.assertEqual(rc, 0, err.getvalue())

    def test_module_note_attach_repeats(self):
        ref = self.e.attach_put("/ST", b"r")
        with mock.patch.object(cli, "Client", lambda: FakeClient(self.e, "/ST")):
            self.run_cli(cli.tf_main, ["note", self.tid, "결과물", "--attach", "memo.md", "--attach", ref])
        atts = self.e.store.thread(self.tid)[-1]["attachments"]
        self.assertEqual([a["hash"] for a in atts], [self.e.attach_put("/ST", b"memo"), ref])
        self.assertEqual(atts[0]["name"], "memo.md")

    def test_module_note_text_file(self):  # issue #424 — 여러 줄 글을 따옴표 대신 파일로
        with mock.patch.object(cli, "Client", lambda: FakeClient(self.e, "/ST")):
            self.run_cli(cli.tf_main, ["note", self.tid, "--text-file", "memo.md"])
        self.assertEqual(self.e.store.thread(self.tid)[-1]["text"], "memo")

    def test_human_note_attach(self):
        self.run_cli(cli.engine_main, ["ticket", "note", self.dir, self.tid, "사진", "--attach", "memo.md"])
        x = self.e.store.thread(self.tid)[-1]
        self.assertEqual((x["author"], x["text"], x["attachments"][0]["name"]), ("@outer", "사진", "memo.md"))


if __name__ == "__main__":
    unittest.main()
