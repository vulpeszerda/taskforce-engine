"""tf done·drop 등 쓰기 명령은 티켓 전체가 아니라 id·status만 찍는다(issue #435)."""
import contextlib
import io
import json
import unittest
from unittest import mock

from taskforce import cli

FULL = {"id": "T-1", "status": "done", "title": "t", "body": "b", "log": [{"x": "테스트 출력" * 100}], "thread": [{"text": "긴 노트"}]}


class FakeClient:
    def call(self, op, **kw):
        return dict(FULL)


def run_tf(*args):
    out = io.StringIO()
    with mock.patch.object(cli, "Client", FakeClient), contextlib.redirect_stdout(out):
        code = cli.tf_main(list(args))
    return code, out.getvalue()


class ShortReply(unittest.TestCase):
    def test_write_commands_print_id_and_status(self):
        for args in (("done", "T-1", "끝"), ("drop", "T-1", "이유"), ("cancel", "T-1"), ("block", "T-1", "T-2"),
                     ("unblock", "T-1", "T-2"), ("ticket", "pause", "T-1"), ("ticket", "edit", "T-1", "--title", "새")):
            code, out = run_tf(*args)
            self.assertEqual((code, json.loads(out)), (0, {"id": "T-1", "status": "done"}), args)

    def test_show_still_prints_whole_ticket(self):
        code, out = run_tf("show", "T-1")
        self.assertEqual((code, json.loads(out)), (0, FULL))


if __name__ == "__main__":
    unittest.main()
