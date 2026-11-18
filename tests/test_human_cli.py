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
            code = cli.engine_main(["ticket", args[0], self.dir, *args[1:]])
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
        code, r, _ = self.run_cli("send", "--via", "moonlet", "--user", "roy", "시장 조사")
        self.assertEqual(code, 0)
        tid = r["id"]
        code, c, _ = self.run_cli("cancel", "--via", "moonlet", "--user", "roy", tid, "필요 없어짐")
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

    def test_tickets_pages(self):
        """끝난 티켓 30건을 10건씩 next로 이어 받는다 — 사이에 새 티켓이 생겨도 겹침·빠짐 없이 최신순(issue #87)."""
        ids = []
        for i in range(30):
            tid = self.e.send("/Leader", "/DV", "ops", {"action": f"일 {i}"})
            self.e.drop("/DV", tid, "끝")
            ids.append(tid)
        got, before = [], []
        for page in range(3):
            code, r, _ = self.run_cli("list", "--to", "/DV", "--status", "closed", "--limit", "10", *before)
            self.assertEqual((code, len(r["tickets"])), (0, 10))
            got += r["tickets"]
            before = ["--before", r["next"]] if r["next"] else []
            if page == 0:  # 받는 사이 새 티켓이 생기고 끝나도 이어 받기가 깨지지 않는다
                self.e.drop("/DV", self.e.send("/Leader", "/DV", "ops", {"action": "새 일"}), "끝")
        self.assertIsNone(r["next"])
        self.assertEqual(sorted(t["id"] for t in got), sorted(ids))
        keys = [(t["updated_at"], t["id"]) for t in got]
        self.assertEqual(keys, sorted(keys, reverse=True))
        row = self.e.store.db.execute("SELECT * FROM tickets WHERE id=?", (got[0]["id"],)).fetchone()
        self.assertEqual(got[0], dashboard._row(self.e, row))  # board의 티켓과 같은 모양

    def test_tickets_status_filter_and_errors(self):
        o = self.e.send("/Leader", "/DV", "ops", {"action": "열림"})
        c = self.e.send("/Leader", "/DV", "ops", {"action": "닫힘"})
        self.e.drop("/DV", c, "끝")
        code, r, _ = self.run_cli("list", "--status", "open")
        self.assertEqual(([t["id"] for t in r["tickets"]], r["next"]), ([o], None))
        code, r, _ = self.run_cli("list", "--to", "/DV", "--status", "todo", "dropped")
        self.assertEqual({t["id"] for t in r["tickets"]}, {o, c})
        code, r, _ = self.run_cli("list", "--to", "/Leader")
        self.assertEqual(r, {"tickets": [], "next": None})
        for bad in (["--before", "엉터리"], ["--status", "없는상태"], ["--limit", "101"], ["--limit", "0"]):
            code, out, err = self.run_cli("list", *bad)
            self.assertEqual((code, out), (1, None), bad)
            self.assertIn("error", last_json(err))

    def test_send_attach_and_read(self):
        """사람이 이미지를 붙여 보내면 Leader가 첨부(이름·크기·MIME)로 보고, 사람 창구로 원본을 꺼낸다(issue #143)."""
        import hashlib
        import os
        png = os.path.join(self.dir, "캡처.png")
        with open(png, "wb") as f:
            f.write(b"\x89PNG fake")
        code, r, _ = self.run_cli("send", "이 버튼 위치가 이상해", "--attach", png)
        self.assertEqual(code, 0)
        t = self.e.get("/Leader", r["id"])
        ref = "sha256:" + hashlib.sha256(b"\x89PNG fake").hexdigest()
        self.assertEqual(t["attachments"], [{"hash": ref, "name": "캡처.png", "size": 9, "mime": "image/png"}])
        code, info, _ = self.run_cli("attachment", ref)
        self.assertEqual((code, info["name"], info["size"], info["mime"]), (0, "캡처.png", 9, "image/png"))
        with open(info["path"], "rb") as f:
            self.assertEqual("sha256:" + hashlib.sha256(f.read()).hexdigest(), ref)
        # 답에도 붙인다 · 없는 파일과 엉터리 참조는 거절
        d = self.e.send("/Leader", "@up", "decision", {"question": "할까?"})
        code, _, _ = self.run_cli("answer", d, "채택", "--attach", ref)
        self.assertEqual(code, 0)
        self.assertEqual([x["hash"] for x in self.e.get("@outer", d)["attachments"]], [ref])
        code, _, err = self.run_cli("send", "x", "--attach", "/없는/파일.png")
        self.assertEqual(code, 1)
        self.assertIn("error", last_json(err))
        code, _, err = self.run_cli("attachment", "sha256:../../tickets.db")
        self.assertEqual(code, 1)

    def test_apply_attach(self):
        """apply --attach <티켓>:<파일>은 그 답의 결과에 붙고, 형식이 틀리면 거절한다(issue #450)."""
        import os
        png = os.path.join(self.dir, "문양.png")
        with open(png, "wb") as f:
            f.write(b"\x89PNG nova")
        d = self.e.send("/Leader", "@up", "decision", {"question": "어느 문양?"})
        ans = os.path.join(self.dir, "answers.txt")
        with open(ans, "w", encoding="utf-8") as f:
            f.write(f"결정 보드 답변\n- {d} | 수정 채택 | 이 그림처럼\n")
        code, r, _ = self.run_cli("apply", ans, "--attach", f"{d}:{png}")
        self.assertEqual((code, r[0]["choice"]), (0, "수정 채택"))
        self.assertEqual([x["name"] for x in self.e.get("@outer", d)["attachments"]], ["문양.png"])
        code, out, err = self.run_cli("apply", ans, "--attach", png)  # <티켓>: 없이
        self.assertEqual((code, out), (1, None))
        self.assertIn("error", last_json(err))

    def test_error_is_json(self):
        code, out, err = self.run_cli("cancel", "T-999999")
        self.assertEqual((code, out), (1, None))
        self.assertIn("error", last_json(err))
        code, out, err = self.run_cli("apply", "/nonexistent/file")
        self.assertEqual(code, 1)
        self.assertIn("error", last_json(err))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(cli.engine_main(["ticket", "board", self.dir + "/없음"]), 1)
        self.assertIn("error", last_json(err.getvalue()))

    def test_old_commands_are_aliases(self):
        """옛 `human <project> …`·`pause <project> <module>`은 새 명령으로 바뀌어 돌고 stderr에 새 이름을 알린다(issue #387)."""
        self.assertEqual(cli.old_alias(["human", "p", "--via", "moonlet", "--user=roy", "tickets", "--to", "/DV"]),
                         ["ticket", "list", "p", "--via", "moonlet", "--user=roy", "--to", "/DV"])
        self.assertEqual(cli.old_alias(["human", "p", "set-model", "DV", "opus"]), ["module", "set-model", "p", "DV", "opus"])
        self.assertEqual(cli.old_alias(["human", "p", "module", "DV"]), ["module", "show", "p", "DV"])
        self.assertEqual(cli.old_alias(["resume", "p", "DV"]), ["module", "resume", "p", "DV"])
        self.assertEqual(cli.old_alias(["ticket", "show", "p", "T-1"]), ["ticket", "show", "p", "T-1"])
        for argv, new in ((["human", self.dir, "send", "옛 명령으로 보냄"], "taskforce ticket send"),
                          (["pause", self.dir, "DV"], "taskforce module pause")):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(cli.engine_main(argv), 0)
            self.assertIn(new, err.getvalue())
        self.assertTrue(self.e.paused("DV"))


if __name__ == "__main__":
    unittest.main()
