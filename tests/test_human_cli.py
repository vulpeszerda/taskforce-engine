"""명령줄 사람 창구(issue #79) — board·summary가 대시보드 API와 같고, cancel, --via/--user 기록, 실패는 JSON 에러."""
import contextlib
import io
import json
import unittest

from taskforce import cli, dashboard

from helpers import module, project


def last_json(s):
    """stderr 마지막 줄의 JSON — 테스트 중에는 앞에 ResourceWarning이 섞일 수 있다."""
    return json.loads(s.strip().splitlines()[-1])


class HumanCLI(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "DV", ["ops"])[1])

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.engine_main(["human", self.dir, *args])
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def test_board_summary_same_as_dashboard(self):
        self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        self.e.send("/Leader", "@up", "decision", {"question": "할까?"})
        code, b, _ = self.run_cli("board")
        self.assertEqual(code, 0)
        want = json.loads(json.dumps(dashboard.board(self.e), default=str))
        b.pop("now"), want.pop("now")
        self.assertEqual(b, want)
        self.assertEqual(len(b["inbox"]), 1)
        code, s, _ = self.run_cli("summary")
        self.assertEqual((code, s["inbox"], s["layer"]), (0, 1, dashboard.summary(self.e)["layer"]))

    def test_send_cancel_with_via(self):
        seq = self.e.last_seq()
        code, r, _ = self.run_cli("--via", "moonlet", "--user", "roy", "send", "시장 조사")
        self.assertEqual(code, 0)
        tid = r["id"]
        code, c, _ = self.run_cli("--via", "moonlet", "--user", "roy", "cancel", tid, "필요 없어짐")
        self.assertEqual((code, c["id"], c["status"]), (0, tid, "cancelled"))
        t = self.e.get("@outer", tid)
        self.assertTrue(any("moonlet 경유로 처리: send — roy" in x["text"] for x in t["thread"]))
        self.assertTrue(any("moonlet 경유로 처리: cancel — roy" in x["text"] for x in t["thread"]))
        evs = [ev for ev in self.e.events_after(seq) if ev["type"] == "human.via_hub"]
        self.assertEqual([(ev["via"], ev["action"], ev["user"]) for ev in evs],
                         [("moonlet", "send", "roy"), ("moonlet", "cancel", "roy")])

    def test_no_via_leaves_no_record(self):
        seq = self.e.last_seq()
        code, r, _ = self.run_cli("send", "x")
        self.assertEqual(code, 0)
        self.assertFalse([ev for ev in self.e.events_after(seq) if ev["type"] == "human.via_hub"])

    def test_error_is_json(self):
        code, out, err = self.run_cli("cancel", "T-999999")
        self.assertEqual((code, out), (1, None))
        self.assertIn("error", last_json(err))
        code, out, err = self.run_cli("apply", "/nonexistent/file")
        self.assertEqual(code, 1)
        self.assertIn("error", last_json(err))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.engine_main(["human", self.dir + "/없음", "board"]), 1)
        self.assertIn("error", last_json(err.getvalue()))


if __name__ == "__main__":
    unittest.main()
