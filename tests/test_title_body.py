"""issue #105 — 티켓 = title(한 줄) + body(마크다운) + data(기계용 JSON). 옛 형식·옛 DB는 data로 옮긴다."""
import contextlib
import gc
import io
import json
import os
import sqlite3
import unittest
from unittest import mock

from taskforce import cli, dashboard
from taskforce.core import Engine, TFError
from taskforce.store import legacy_text

from helpers import module, project

SCHEMA = '{"type": "object", "required": ["issue"], "properties": {"issue": {"type": "integer"}}}'


class Envelope(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "DV", ["engine-fix"], schemas={"engine-fix": SCHEMA})[1])

    def test_send_stores_title_body_data(self):
        tid = self.e.send("/Leader", "/DV", "engine-fix", "## 배경\n\n고칠 issue예요.", title="issue #94 고치기",
                          data={"issue": 94})
        t = self.e.get("/DV", tid)
        self.assertEqual((t["title"], t["body"], t["data"]), ("issue #94 고치기", "## 배경\n\n고칠 issue예요.", {"issue": 94}))
        self.assertEqual(self.e.queue("/DV")[0]["title"], "issue #94 고치기")

    def test_data_checked_by_schema(self):
        with self.assertRaisesRegex(TFError, "data가 스키마"):
            self.e.send("/Leader", "/DV", "engine-fix", "본문", title="제목", data={"issue": "94"})

    def test_format_rejected(self):
        bad = [({"title": "", "body": "본문"}, "title"), ({"title": "두\n줄", "body": "본문"}, "한 줄"),
               ({"title": "가" * 81, "body": "본문"}, "80자"), ({"title": "제목", "body": "  "}, "body"),
               ({"title": "제목"}, "body"), ({"body": "본문"}, "title")]
        for kw, msg in bad:
            with self.assertRaisesRegex(TFError, msg):
                self.e.send("/DV", "/Leader", "report", kw.get("body"), title=kw.get("title"))
        self.assertEqual(self.e.observe("@outer", type_prefix="ticket.rejected")[-1]["kind"], "report")

    def test_legacy_dict_becomes_data(self):
        tid = self.e.send("/DV", "/Leader", "report", {"summary": "첫 줄 요약\n\n자세히", "n": 3})
        t = self.e.get("/Leader", tid)
        self.assertEqual((t["title"], t["data"]["n"]), ("첫 줄 요약", 3))
        self.assertIn("자세히", t["body"])
        self.assertEqual(legacy_text("ping", {}), ("ping 티켓", "ping 티켓"))

    def test_legacy_title_from_first_text(self):
        """정해진 칸이 없으면 data의 첫 글자 값·목록의 첫 글자 항목으로 제목을 만든다(issue #297)."""
        self.assertEqual(legacy_text("recall", {"query": "launchd 경로\n더"})[0], "launchd 경로")
        self.assertEqual(legacy_text("record", {"facts": [{"x": 1}, "  ", "첫 사실"], "source": "ST-72"})[0], "첫 사실")
        self.assertEqual(legacy_text("record", {"facts": [], "source": "ST-72"})[0], "ST-72")
        self.assertEqual(legacy_text("ping", {"n": 3, "tags": []})[0], "ping 티켓")

    def test_amend_and_supersede(self):
        tid = self.e.send("/Leader", "/DV", "engine-fix", "옛 본문", title="옛 제목", data={"issue": 1})
        t = self.e.amend("/Leader", tid, title="새 제목", body="새 본문")
        self.assertEqual((t["title"], t["body"], t["data"]), ("새 제목", "새 본문", {"issue": 1}))
        with self.assertRaisesRegex(TFError, "한 줄"):
            self.e.amend("/Leader", tid, title="a\nb")
        new = self.e.supersede("/Leader", tid, data={"issue": 2})
        n = self.e.get("/Leader", new)
        self.assertEqual((n["title"], n["body"], n["data"]), ("새 제목", "새 본문", {"issue": 2}))

    def test_incident_and_timer_have_titles(self):
        self.e.incident("DV", "홈의 module.toml을 읽지 못했어요")
        r = self.e.store.db.execute("SELECT title, body FROM tickets WHERE kind='incident'").fetchone()
        self.assertTrue(r["title"].startswith("/DV 이상: "))
        self.assertIn("읽지 못했어요", r["body"])


class Migrate(unittest.TestCase):
    def test_old_db_moves_body_to_data(self):
        d, e = project()
        e.register(module(d, "Leader", ["decision"])[1])
        path = e.store.path
        e.store.db.conn.close()
        con = sqlite3.connect(path)  # issue #105 이전의 표: title·data 칸이 없고 body가 JSON
        con.executescript("ALTER TABLE tickets DROP COLUMN title; ALTER TABLE tickets DROP COLUMN data; "
                          "PRAGMA user_version=0;")  # 옛 DB에는 스키마 버전이 없다(issue #120)
        con.execute("INSERT INTO tickets(id,from_addr,to_addr,queue,kind,priority,status,body,trace,created_at,updated_at)"
                    " VALUES('T-000001','/AU','/Leader','inbox','decision','P2','todo',?,'/:T-000001',0,0)",
                    (json.dumps({"question": "R&R 바꿀까?", "module": "AU", "charter": "abc"}),))
        con.commit()
        con.close()
        t = Engine(d).get("@outer", "T-000001")
        self.assertEqual((t["title"], t["data"]["module"]), ("R&R 바꿀까?", "AU"))
        self.assertIn("- **charter**: abc", t["body"])


class FakeClient:
    calls = []

    def call(self, op, **kw):
        FakeClient.calls.append((op, kw))
        return {}


class CLI(unittest.TestCase):
    def run_tf(self, *args, stdin=""):
        FakeClient.calls = []
        err = io.StringIO()
        gc.collect()  # 앞선 테스트가 닫지 않은 DB 연결의 ResourceWarning이 잡은 stderr에 섞이지 않게
        with mock.patch.object(cli, "Client", FakeClient), mock.patch("sys.stdin", io.StringIO(stdin)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = cli.tf_main(list(args))
        return code, (FakeClient.calls[-1][1] if FakeClient.calls else None), err.getvalue()

    def test_send_title_body_data(self):
        code, kw, err = self.run_tf("send", "/DV", "engine-fix", "--title", "고치기", "--body-file", "-",
                                    "--data", '{"issue": 94}', stdin="## 배경\n본문")
        self.assertEqual((code, kw["title"], kw["body"], kw["data"]), (0, "고치기", "## 배경\n본문", {"issue": 94}))
        self.assertEqual(err, "")

    def test_send_legacy_positional_warns(self):
        code, kw, err = self.run_tf("send", "/LN", "signal", '{"subject": "T-1"}')
        self.assertEqual((code, kw["data"], kw["title"], kw["body"]), (0, {"subject": "T-1"}, None, None))
        self.assertIn("--title", err)
        code, kw, err = self.run_tf("send", "/LN", "signal", "{}", "--data", "{}")
        self.assertEqual((code, kw), (2, None))

    def test_done_result_file(self):
        p = os.path.join(project()[0], "r.md")
        with open(p, "w") as f:
            f.write("머지했어요.\n\n- PR #1")
        code, kw, _ = self.run_tf("done", "T-1", "--result-file", p)
        self.assertEqual(kw["result"], "머지했어요.\n\n- PR #1")

    def test_human_send_and_show(self):
        d, e = project()
        e.register(module(d, "Leader", ["directive"])[1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.engine_main(["human", d, "send", "# 시장 조사\n\n경쟁사 세 곳을 봐 줘."])
        tid = json.loads(out.getvalue())["id"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.engine_main(["human", d, "show", tid])
        t = json.loads(out.getvalue())
        self.assertEqual((t["title"], t["body"], t["data"]["text"]),
                         ("시장 조사", "# 시장 조사\n\n경쟁사 세 곳을 봐 줘.", "# 시장 조사\n\n경쟁사 세 곳을 봐 줘."))


class Dashboard(unittest.TestCase):
    def test_inbox_and_detail_render_markdown(self):
        d, e = project()
        e.register(module(d, "Leader", ["report"])[1])
        tid = e.send("/Leader", "@up", "report", "## 한 일\n\n- **PR #1** 머지", title="오늘 한 일")
        card = dashboard.board(e)["inbox"][0]
        self.assertEqual(card["title"], "오늘 한 일")
        self.assertIn("<b>PR #1</b>", card["md"])
        self.assertIn("<h4>한 일</h4>", dashboard.ticket(e, tid)["md"])


if __name__ == "__main__":
    unittest.main()
