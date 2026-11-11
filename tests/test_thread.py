"""티켓 진행 스레드(issue #46) — 모듈·사람·엔진이 이어 쓰는 기록, 실행 실패 에러도 여기에."""
import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest

from taskforce import cli
from taskforce.core import TFError
from taskforce.dashboard import act
from taskforce.runner import Runner
from taskforce.sdk.agent_module import thread_view
from taskforce.sdk.claude import AgentResult, classify
from taskforce.server import OPS, Service

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 티켓을 잡고 진행을 남긴 뒤, stderr에 에러를 찍고 SDK처럼 실패 종류를 실어 죽는 모듈
FAILING = f"""
#!{sys.executable}
import json, sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
t = c.call("next")
if not t:
    sys.exit(0)
c.call("take", id=t["id"])
c.call("note", id=t["id"], text="자료를 읽기 시작\\n두 번째 줄")
print("API Error: usage limit reached", file=sys.stderr)
print(json.dumps({{"handled": [t["id"]], "failure": "quota", "error": "Claude usage limit reached — 3시에 풀림"}}))
sys.exit(1)
"""


class Thread(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("ST", ["recall"]),
                         ("AU", ["audit-request"]), ("DV", ["ops"])):
            md, mp = module(self.dir, mid, acc)
            self.e.register(mp)

    def entries(self, tid, type_=None):
        return [x for x in self.e.store.thread(tid) if type_ is None or x["type"] == type_]

    def test_note_only_owner_sender_and_human(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.e.note("/ST", t, "주인이 남김\n여러 줄")
        self.e.note("/Leader", t, "보낸 쪽이 남김")
        self.e.note("@outer", t, "사람이 남김")
        for who in ("/AU", "/DV"):
            with self.assertRaises(TFError):
                self.e.note(who, t, "남의 티켓")
        for bad in ("", "   ", "x" * 4001):
            with self.assertRaises(TFError):
                self.e.note("/ST", t, bad)
        notes = self.entries(t, "note")
        self.assertEqual([(n["author"], n["text"]) for n in notes],
                         [("/ST", "주인이 남김\n여러 줄"), ("/Leader", "보낸 쪽이 남김"), ("@outer", "사람이 남김")])
        self.assertEqual(self.e.get("/Leader", t)["thread"], self.e.store.thread(t))  # tf show·API에도 실린다

    def test_append_only(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.e.note("/ST", t, "첫째")
        before = self.e.store.thread(t)
        self.e.note("/ST", t, "둘째")
        after = self.e.store.thread(t)
        self.assertEqual(after[:len(before)], before)  # 앞 항목은 그대로
        self.assertEqual([x["seq"] for x in after], list(range(1, len(after) + 1)))
        self.assertFalse({op for op in OPS if "thread" in op or op.startswith("note_")})  # 고치기·지우기 연산 없음

    def test_progress_goes_to_thread(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.e.take("/ST", t)
        self.e.progress("/ST", t, "1단계")
        self.e.progress("/ST", t, "2단계")
        self.assertEqual([(x["author"], x["text"]) for x in self.entries(t, "progress")],
                         [("/ST", "1단계"), ("/ST", "2단계")])

    def test_engine_system_entries(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        self.e.take("/Leader", a, run_id="R-000001")
        b = self.e.send("/Leader", "/ST", "recall", {"q": "x"}, blocks=a)
        self.e.take("/ST", b)
        self.e.done("/ST", b, "3건")
        sys_a = [x["text"] for x in self.entries(a, "system")]
        self.assertTrue(any("R-000001" in s and "doing" in s for s in sys_a), sys_a)       # 실행 시작
        self.assertTrue(any(b in s and "내려놓음" in s for s in sys_a), sys_a)             # 블로커가 걸림
        self.assertTrue(any(b in s and "끝남(done)" in s for s in sys_a), sys_a)           # 블로커가 풀림
        self.assertTrue(any("doing → done" in s for s in (x["text"] for x in self.entries(b, "system"))))
        self.assertTrue(all(x["author"] == "@engine" for x in self.entries(a, "system")))

    def test_done_note_keeps_result_short(self):
        # 긴 result는 스레드에 앞 200자만, 전문은 result 칸에(issue #97)
        long = "가" * 250
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.e.take("/ST", t)
        self.e.done("/ST", t, long)
        done = [x["text"] for x in self.entries(t, "system") if "doing → done" in x["text"]][-1]
        self.assertTrue(done.endswith(": " + "가" * 200 + "…"), done)
        self.assertEqual(self.e.store.ticket_full(t)["result"], long)

    def test_deadline_entry(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"}, deadline=self.e.clock() - 1)
        self.e.tick_time(0)
        self.assertTrue(any("기한" in x["text"] for x in self.entries(t, "system")))

    def test_run_failure_error_entries_and_drop(self):
        r = Runner(self.e, "unix:/nowhere")
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        for i, (code, summary) in enumerate(((1, {"failure": "quota", "error": "usage limit reached"}), (2, None))):
            rid = f"R-00000{i + 1}"
            with self.e.store.tx() as db:
                db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                           (rid, "ST", "oneshot", rid, self.e.clock(), "running"))
            with open(os.path.join(self.e.dir, "runs", rid + ".err"), "w") as f:
                f.write("Traceback …\nConnectionResetError: 끊김\n")
            self.e.take("/ST", t, run_id=rid)
            r._end(rid, "ST", code, summary)
        errs = self.entries(t, "error")
        self.assertEqual(len(errs), 2)
        self.assertIn("R-000001", errs[0]["text"])
        self.assertIn("종료 코드 1", errs[0]["text"])
        self.assertIn("종류 quota", errs[0]["text"])
        self.assertIn("usage limit reached", errs[0]["text"])
        self.assertIn("종류 알 수 없음", errs[1]["text"])          # 요약이 없으면 엔진은 종류를 정하지 않는다
        self.assertIn("ConnectionResetError", errs[1]["text"])     # 대신 stderr 끝부분
        sys_t = [x["text"] for x in self.entries(t, "system")]
        self.assertTrue(any("실패 1회째" in s for s in sys_t))
        self.assertTrue(any("포기" in s for s in sys_t))
        self.assertEqual(self.e.store.ticket(t)["status"], "dropped")
        ended = [ev for ev in self.e.observe("@outer", type_prefix="run.ended")]
        self.assertEqual(ended[0]["failure"], "quota")
        self.assertIsNone(ended[1]["failure"])

    def test_error_message_is_capped(self):
        r = Runner(self.e, "unix:/nowhere")
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES('R-1','ST','oneshot','h',0,'running')")
        self.e.take("/ST", t, run_id="R-1")
        r._end("R-1", "ST", 1, {"failure": "other", "error": "가" * 5000})
        txt = self.entries(t, "error")[0]["text"]
        self.assertLess(txt.count("가"), 2001)

    def test_ticket_note_event_for_watch(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        seq = self.e.subscribe("@outer")["seq"]
        self.e.take("/ST", t)
        self.e.progress("/ST", t, "한 줄")
        self.e.note("/ST", t, "첫 줄 요약\n" + "긴 본문 " * 200)
        got = self.e.subscribe("@outer", seq, ["ticket.note"], timeout=0)["events"]
        self.assertEqual(len(got), 1)  # system·progress 항목은 이미 다른 사건이 있어 ticket.note를 내지 않는다
        ev = got[0]
        self.assertEqual((ev["ticket"], ev["author"], ev["note_type"], ev["first_line"]),
                         (t, "/ST", "note", "첫 줄 요약"))
        self.assertEqual(ev["thread_seq"], self.entries(t, "note")[0]["seq"])
        self.assertGreater(ev["seq"], seq)  # 층 순번(seq)은 덮어쓰지 않는다
        self.assertNotIn("text", ev)  # 전문은 싣지 않는다
        buf = io.StringIO()
        n = []
        cli.watch(self.e, ["ticket.note"], since_seq=seq, out=buf, until=lambda: n.append(1) or len(n) > 1, poll=0)
        self.assertIn('"ticket.note"', buf.getvalue())

    def test_run_logs_permissions(self):
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status,exit_code) "
                       "VALUES('R-000009','ST','oneshot','h',0,'failed',1)")
        for k, s in (("out", '{"handled":[]}\n'), ("err", "boom\n")):
            with open(os.path.join(self.e.dir, "runs", f"R-000009.{k}"), "w") as f:
                f.write(s)
        for who in ("/ST", "/Leader", "/AU", "@outer"):
            r = self.e.run_logs(who, "R-000009")
            self.assertEqual((r["stdout"], r["stderr"]), ('{"handled":[]}\n', "boom\n"))
        with self.assertRaises(TFError):
            self.e.run_logs("/DV", "R-000009")
        with self.assertRaises(TFError):
            self.e.run_logs("@outer", "R-999999")

    def test_human_cli_and_dashboard(self):
        t = self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.engine_main(["ticket", "note", self.dir, t, "사람 메모"]), 0)
        act(self.e, "note", {"id": t, "text": "대시보드 메모"})
        with self.assertRaises(TFError):
            act(self.e, "note", {"id": t, "text": ""})
        self.assertEqual([x["text"] for x in self.entries(t, "note")], ["사람 메모", "대시보드 메모"])
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES('R-1','ST','oneshot','h',0,'ok')")
        with open(os.path.join(self.e.dir, "runs", "R-1.err"), "w") as f:
            f.write("에러 전문")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.engine_main(["logs", self.dir, "R-1", "--stream", "err"]), 0)
        self.assertEqual(out.getvalue(), "에러 전문")

    def test_old_db_gets_thread_table(self):
        self.e.store.db.execute("DROP TABLE thread")
        from taskforce.core import Engine
        e2 = Engine(self.dir)
        t = e2.send("/Leader", "/ST", "recall", {"q": "x"})
        e2.note("/ST", t, "새 표")
        self.assertEqual(e2.store.thread(t)[0]["text"], "새 표")


class Classify(unittest.TestCase):
    def test_kinds(self):
        cases = [
            (AgentResult(ok=True), None),
            (AgentResult(stalled=True, exit_code=-9), "stall"),
            (AgentResult(text="Claude AI usage limit reached|1793170000", exit_code=1), "quota"),
            (AgentResult(error="API Error: 429 Too Many Requests", exit_code=1), "quota"),
            (AgentResult(error="Invalid API key · Please run /login", exit_code=1), "auth"),
            (AgentResult(error="OAuth token has expired", exit_code=1), "auth"),
            (AgentResult(error="fetch failed: ECONNRESET", exit_code=1), "network"),
            (AgentResult(error="Segmentation fault", exit_code=-11), "crash"),
            (AgentResult(error="", exit_code=1), "crash"),
            (AgentResult(text="작업 중 판단 오류", exit_code=1), "other"),
        ]
        for res, want in cases:
            self.assertEqual(classify(res), want, res)


class FlowFailure(unittest.TestCase):
    """실제 모듈 프로세스가 티켓을 잡고 실패하면, 잡고 있던 티켓 스레드에 note → error(종류 포함)가 쌓인다."""

    def setUp(self):
        self.dir, self.e = project()
        md, mp = module(self.dir, "Leader", ["directive", "incident"], command=["./run"])
        script(md, "run", "#!/bin/sh\nexit 0\n")
        self.e.register(mp)
        md, mp = module(self.dir, "Fail", ["ops"], command=["./run"])
        script(md, "run", FAILING)
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.05, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        self.stop = True
        self.svc._wake.set()
        self.th.join(5)

    def test_failure_lands_in_thread(self):
        t = self.e.send("/Leader", "/Fail", "ops", {"action": "x"}, _trusted=True)
        end = time.time() + 15
        while time.time() < end and self.e.store.ticket(t)["status"] != "dropped":
            time.sleep(0.05)
        self.assertEqual(self.e.store.ticket(t)["status"], "dropped")
        th = self.e.store.thread(t)
        kinds = [(x["author"], x["type"]) for x in th]
        self.assertIn(("/Fail", "note"), kinds)
        errs = [x for x in th if x["type"] == "error"]
        self.assertEqual(len(errs), 2)
        self.assertIn("종류 quota", errs[0]["text"])
        self.assertIn("3시에 풀림", errs[0]["text"])
        # 모듈의 note가 같은 실행의 에러보다 앞에 온다(시간순)
        self.assertLess(next(x["seq"] for x in th if x["type"] == "note"), errs[0]["seq"])
        rid = self.e.store.db.execute("SELECT id FROM runs WHERE module='Fail' ORDER BY id LIMIT 1").fetchone()["id"]
        self.assertIn("usage limit reached", self.e.run_logs("@outer", rid)["stderr"])


class PromptView(unittest.TestCase):
    """모듈 프롬프트에는 스레드를 골라 넣는다(issue #135) — 저장된 스레드·tf show는 그대로."""
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["report"]), ("ST", ["recall"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def fail_run(self, t, rid, msg):
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                       (rid, "ST", "oneshot", rid, self.e.clock(), "running"))
        self.e.take("/ST", t, run_id=rid)
        self.e.progress("/ST", t, "진행 한 줄")
        Runner(self.e, "unix:/nowhere")._end(rid, "ST", 75, {"failure": "quota", "error": msg})  # 세지 않는 실패 — 다시 todo

    def test_split_and_filter(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.e.note("@outer", t, "사람: 범위를 줄여라")
        self.fail_run(t, "R-1", "첫 실패")
        self.e.note("/ST", t, "결정: A로 간다")
        self.e.note("/Leader", t, "보낸 쪽: 마감 당김")
        self.fail_run(t, "R-2", "둘째 실패")
        self.e.take("/ST", t, run_id="R-3")  # 지금 실행
        full = self.e.store.ticket_full(t)
        v = thread_view(full)
        self.assertNotIn("thread", v)
        self.assertEqual([c["author"] for c in v["comments"]], ["@outer", "/Leader"])
        self.assertEqual([n["text"] for n in v["notes"]], ["결정: A로 간다"])
        self.assertEqual(len(v["errors"]), 1)                      # 앞선 실행(R-2) 이후 것만
        self.assertIn("둘째 실패", v["errors"][0]["text"])
        flat = json.dumps(v, ensure_ascii=False)
        self.assertNotIn("진행 한 줄", flat)                         # progress 없음
        self.assertNotIn("꺼냄", flat)                               # system 없음
        self.assertEqual(self.e.get("@outer", t)["thread"], self.e.store.thread(t))  # 사람이 보는 것은 전체 그대로
        self.assertTrue(any(x["type"] == "system" for x in self.e.get("@outer", t)["thread"]))

    def test_notes_cap_drops_oldest(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        for i in range(5):
            self.e.note("/ST", t, f"{i}" * 100)
        v = thread_view(self.e.store.ticket_full(t), notes_max=250)
        self.assertEqual([n["text"][0] for n in v["notes"]], ["3", "4"])
        self.assertIn("앞의 3개 생략", v["notes_omitted"])
        self.assertIn(f"tf show {t}", v["notes_omitted"])
        self.assertNotIn("notes_omitted", thread_view(self.e.store.ticket_full(t)))

    def test_empty_thread(self):
        t = self.e.send("/Leader", "/ST", "recall", {"q": "x"})
        self.assertEqual(thread_view(self.e.store.ticket_full(t)), {})


if __name__ == "__main__":
    unittest.main()
