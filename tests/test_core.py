"""엔진 핵심 규칙 — INTERFACE.md(taskforce/1)의 각 절을 그대로 검증한다."""
import json
import unittest

from taskforce.core import TFError

from helpers import module, project


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]),
                         ("AU", ["audit-request"]), ("ST", ["record", "recall"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])


class AddressRules(Base):
    def test_up_only_leader(self):
        with self.assertRaisesRegex(TFError, "Leader만"):
            self.e.send("/ST", "@up", "decision", {"question": "Q?"})
        self.assertTrue(self.e.send("/Leader", "@up", "decision", {"question": "Q?"}))

    def test_up_au_only_au(self):
        with self.assertRaisesRegex(TFError, "AU만"):
            self.e.send("/Leader", "@up:AU", "report", {})
        self.assertTrue(self.e.send("/AU", "@up:AU", "report", {}))

    def test_outside_only_to_leader(self):
        with self.assertRaisesRegex(TFError, "Leader에게만"):
            self.e.send("@outer", "/ST", "recall", {})
        self.assertTrue(self.e.send("@outer", "/Leader", "directive", {"text": "hi"}))

    def test_unknown_address_and_kind(self):
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.send("/Leader", "/Nope", "recall", {})
        with self.assertRaisesRegex(TFError, "받지 않아요"):
            self.e.send("/Leader", "/ST", "build", {})

    def test_everyone_accepts_improve(self):
        self.assertTrue(self.e.send("/AU", "/ST", "improve", {"observation": "x", "suggestion": "y"}))

    def test_up_kinds(self):
        with self.assertRaisesRegex(TFError, "바깥으로는"):
            self.e.send("/Leader", "@up", "recall", {})

    def test_schema(self):
        self.e.register(module(self.dir, "LN", ["signal"], schemas={
            "signal": '{"type":"object","required":["subject"],"properties":{"subject":{"type":"string"}}}'})[1])
        with self.assertRaisesRegex(TFError, "필수"):
            self.e.send("/Leader", "/LN", "signal", {})
        self.assertTrue(self.e.send("/Leader", "/LN", "signal", {"subject": "T-1"}))

    def test_rejections_are_observed(self):
        try:
            self.e.send("/ST", "@up", "decision", {"question": "Q?"})
        except TFError:
            pass
        with open(self.e.events_path) as f:
            self.assertIn("ticket.rejected", f.read())


class Queues(Base):
    def test_self_goes_to_backlog_others_to_inbox(self):
        a = self.e.send("/ST", "@self", "record", {})
        b = self.e.send("/Leader", "/ST", "record", {})
        self.assertEqual(self.e.store.ticket(a)["queue"], "backlog")
        self.assertEqual(self.e.store.ticket(b)["queue"], "inbox")

    def test_next_order(self):
        low = self.e.send("/Leader", "/ST", "record", {}, priority="P3")
        back = self.e.send("/ST", "@self", "record", {}, priority="P1")
        inbox = self.e.send("/Leader", "/ST", "record", {}, priority="P1")
        self.assertEqual(self.e.next("/ST")["id"], inbox)  # 같은 급이면 inbox 먼저
        self.e.take("/ST", inbox); self.e.done("/ST", inbox, "ok")
        self.assertEqual(self.e.next("/ST")["id"], back)
        self.e.take("/ST", back); self.e.done("/ST", back, "ok")
        self.assertEqual(self.e.next("/ST")["id"], low)

    def test_only_owner_can_take(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "주인"):
            self.e.take("/DV", t)

    def test_finish_needs_result(self):  # issue #185 — 결과는 사람이 읽는 칸
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        for blank in ("", "  \n"):
            with self.assertRaisesRegex(TFError, "결과가 비어"):
                self.e.done("/ST", t, blank)
            with self.assertRaisesRegex(TFError, "drop 이유가 비어"):
                self.e.drop("/ST", t, blank)
        self.assertEqual(self.e.store.ticket(t)["status"], "doing")
        self.e.done("/ST", t, "기록함")
        u = self.e.send("/Leader", "@up", "decision", {"question": "Q?"})
        self.e.done("@outer", u, "")  # 바깥(사람·바깥 층 거울)은 그대로
        self.assertEqual(self.e.store.ticket(u)["status"], "done")


class Blockers(Base):
    def test_blocker_flow_and_result_copy(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        self.e.take("/Leader", a)
        r1 = self.e.send("/Leader", "/ST", "recall", {"query": "q1"}, blocks=a)
        r2 = self.e.send("/Leader", "/DV", "build", {}, blocks=a)
        self.assertEqual(self.e.store.ticket(a)["status"], "todo")  # 블로커를 걸면 내려놓음
        self.assertEqual(self.e.store.ticket(r1)["priority"], self.e.store.ticket(a)["priority"])  # 우선순위 상속
        self.assertEqual(self.e.store.ticket(r1)["trace"], self.e.store.ticket(a)["trace"])
        self.assertIsNone(self.e.next("/Leader"))
        self.e.take("/ST", r1); self.e.done("/ST", r1, "팩 결과")
        self.assertIsNone(self.e.next("/Leader"))  # 전부 끝나야 꺼냄
        self.e.take("/DV", r2); self.e.drop("/DV", r2, "못 함")  # 실패도 해소
        n = self.e.next("/Leader")
        self.assertEqual(n["id"], a)
        logs = [(l["type"], l["data"]["blocker"], l["data"]["outcome"]) for l in n["log"]]
        self.assertIn(("blocker_resolved", r1, "done"), logs)
        self.assertIn(("blocker_resolved", r2, "dropped"), logs)
        self.assertEqual(n["log"][0]["data"]["result"], "팩 결과")

    def test_resolved_ticket_waits_for_live_run(self):  # issue #289
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사"})
        with self.e.store.tx() as db:
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,status) VALUES(?,?,?,?,?,?)",
                       ("R-1", "Leader", "oneshot", "h", self.e.clock(), "running"))
        self.e.take("/Leader", a, run_id="R-1")
        r = self.e.send("/Leader", "/ST", "recall", {"query": "q"}, blocks=a)
        self.e.take("/ST", r); self.e.done("/ST", r, "결과")  # 블로커를 건 실행 R-1이 아직 도는 중에 풀림
        self.assertIsNone(self.e.next("/Leader"))
        self.assertEqual(self.e.work_queue("Leader"), [])
        with self.e.store.tx() as db:
            db.execute("UPDATE runs SET status='ok' WHERE id='R-1'")
        self.assertEqual(self.e.next("/Leader")["id"], a)  # 그 실행이 끝나면 다시 온다

    def test_block_only_own_ticket(self):
        a = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "내 티켓"):
            self.e.send("/DV", "/ST", "recall", {}, blocks=a)

    def leader_tickets(self, n):
        return [self.e.send("@outer", "/Leader", "directive", {"text": str(i)}) for i in range(n)]

    def test_block_rejects_cycles(self):  # issue #168
        a, b, c = self.leader_tickets(3)
        with self.assertRaisesRegex(TFError, f"고리가 생김 {a} → {a}"):
            self.e.block("/Leader", a, a)
        self.e.block("/Leader", a, b)
        with self.assertRaisesRegex(TFError, f"고리가 생김 {b} → {a} → {b}"):
            self.e.block("/Leader", b, a)  # 직접 고리
        self.e.block("/Leader", b, c)
        with self.assertRaisesRegex(TFError, f"고리가 생김 {c} → {a} → {b} → {c}"):
            self.e.block("/Leader", c, a)  # 건너는 고리
        self.assertEqual(self.e.store.open_blockers(c), [])
        self.e.unblock("/Leader", a, b)
        self.e.block("/Leader", c, a)  # 고리가 끊기면 걸 수 있다
        self.assertEqual(self.e.store.open_blockers(c), [a])

    def system_notes(self, tid):
        return [x["text"] for x in self.e.store.thread(tid) if x["type"] == "system"]

    def test_human_wait_warns(self):  # issue #176 — 세 모듈 교착: 캡처 → 시안 → 결정 → 사람
        d = self.e.send("/Leader", "/DV", "build", {})
        u = self.e.send("/Leader", "/ST", "record", {})
        r = self.e.block("/DV", d, u)  # 아직 사람 결정에 막히지 않음
        self.assertNotIn("warning", r)
        l = self.e.send("/ST", "/Leader", "decision", {}, blocks=u)
        self.assertFalse(any("사람 결정" in n for n in self.system_notes(d)))
        up = self.e.send("/Leader", "@up", "decision", {"question": "Q?"}, blocks=l)  # 나중에 사람 결정 뒤에 섬
        self.assertFalse(any("경고" in n for n in self.system_notes(l)))  # 직접 escalate는 일부러 기다림
        for w in (d, u):
            self.assertTrue(any(f"{l} → {up} → @up" in n for n in self.system_notes(w)), w)
        self.assertTrue(any(f"{d} → {u} → {l} → {up}" in n for n in self.system_notes(d)))
        with open(self.e.events_path) as f:
            self.assertEqual(f.read().count("blocker.human_wait"), 2)
        self.e.send("/Leader", "@up", "decision", {"question": "Q?"}, blocks=l)  # 이미 사람 결정 뒤 — 다시 알리지 않음
        with open(self.e.events_path) as f:
            self.assertEqual(f.read().count("blocker.human_wait"), 2)
        d2 = self.e.send("/Leader", "/DV", "build", {})
        r = self.e.block("/DV", d2, u)  # 걸 때 이미 막혀 있음 — 걸되 경고
        self.assertEqual(r["warning"].split(" — ")[0], f"경고: {u} → {l} → {up} → @up 사람 결정 대기")
        self.assertEqual(self.e.store.open_blockers(d2), [u])
        self.assertTrue(any("경고" in n for n in self.system_notes(d2)))

    def test_block_concurrent_mutual(self):  # 두 실행이 동시에 서로를 걸어도 하나만 받아들인다
        import threading
        a, b = self.leader_tickets(2)
        start, errors = threading.Barrier(2), []

        def go(x, y):
            start.wait()
            try:
                self.e.block("/Leader", x, y)
            except TFError as e:
                errors.append(str(e))
        ts = [threading.Thread(target=go, args=p) for p in ((a, b), (b, a))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(errors), 1)
        self.assertIn("고리가 생김", errors[0])
        self.assertEqual(len(self.e.store.open_blockers(a)) + len(self.e.store.open_blockers(b)), 1)


class StaleTickets(Base):
    def test_supersede_moves_blockers(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "x"})
        r = self.e.send("/Leader", "/ST", "recall", {"query": "old"}, blocks=a)
        new = self.e.supersede("/Leader", r, body={"query": "new"})
        self.assertEqual(self.e.store.ticket(r)["status"], "cancelled")
        self.assertEqual(self.e.store.ticket(r)["superseded_by"], new)
        self.assertEqual(self.e.store.open_blockers(a), [new])

    def test_refs_premise_changed(self):
        base = self.e.send("/Leader", "/DV", "build", {})
        dep = self.e.send("/Leader", "/ST", "record", {}, refs=[base])
        self.e.cancel("/Leader", base, "방향 바뀜")
        self.assertIn("premise_changed", [l["type"] for l in self.e.store.ticket_full(dep)["log"]])

    def test_cancel_doing_is_a_request(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        self.e.cancel("/Leader", t, "그만")
        full = self.e.store.ticket_full(t)
        self.assertEqual(full["status"], "doing")
        self.assertEqual(full["log"][-1]["type"], "cancel_request")

    def test_edit_permissions(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "보낸 쪽"):
            self.e.edit("/DV", t, priority="P1")
        self.e.edit("/Leader", t, priority="P1")
        self.assertEqual(self.e.store.ticket(t)["priority"], "P1")


class Progress(Base):
    """issue #37 — doing 중 '지금 하는 일' 한 줄, 이력은 log."""

    def test_owner_only_and_doing_only(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        with self.assertRaisesRegex(TFError, "doing일 때만"):
            self.e.progress("/ST", t, "아직 안 꺼냄")
        self.e.take("/ST", t)
        with self.assertRaisesRegex(TFError, "주인"):
            self.e.progress("/Leader", t, "남의 티켓")
        r = self.e.progress("/ST", t, "자료 찾는 중")
        self.assertEqual(r["progress"], "자료 찾는 중")
        self.assertEqual(self.e.store.ticket(t)["progress"], "자료 찾는 중")
        self.assertIsNotNone(self.e.store.ticket(t)["progress_at"])

    def test_after_blocker_hint(self):
        """issue #95 — 블로커를 건 직후엔 todo라 거절, 문구가 '블로커 전에 progress'를 알려 준다. note는 받는다."""
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        self.e.progress("/ST", t, "DV 설치 기다리는 중")
        self.e.send("/ST", "/DV", "build", {}, blocks=t)
        with self.assertRaisesRegex(TFError, "블로커를 걸기 전에 progress"):
            self.e.progress("/ST", t, "걸고 나서")
        self.e.note("/ST", t, "걸고 나서 note는 됨")

    def test_one_line_and_length(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        for bad in ("", "  ", "두\n줄", "x" * 201):
            with self.assertRaises(TFError):
                self.e.progress("/ST", t, bad)
        self.e.progress("/ST", t, "x" * 200)

    def test_history_in_log_and_cleared_on_finish(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        self.e.progress("/ST", t, "1단계")
        self.e.progress("/ST", t, "2단계")
        self.e.done("/ST", t, "끝")
        full = self.e.store.ticket_full(t)
        self.assertIsNone(full["progress"])
        self.assertIsNone(full["progress_at"])
        self.assertEqual([l["data"]["text"] for l in full["log"] if l["type"] == "progress"], ["1단계", "2단계"])
        with self.assertRaisesRegex(TFError, "doing일 때만"):
            self.e.progress("/ST", t, "끝난 뒤")
        with open(self.e.events_path) as f:
            self.assertNotIn("2단계", f.read())  # 관찰 기록엔 내용을 싣지 않는다

    def test_cleared_on_drop(self):
        t = self.e.send("/Leader", "/ST", "record", {})
        self.e.take("/ST", t)
        self.e.progress("/ST", t, "하는 중")
        self.e.drop("/ST", t, "못 함")
        self.assertIsNone(self.e.store.ticket(t)["progress"])

    def test_old_db_gets_columns(self):
        import os
        import sqlite3
        from taskforce.store import Store
        p = os.path.join(self.dir, "old.db")
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE tickets (id TEXT PRIMARY KEY, from_addr TEXT NOT NULL, to_addr TEXT NOT NULL, "
                  "queue TEXT NOT NULL, kind TEXT NOT NULL, priority TEXT NOT NULL, status TEXT NOT NULL, "
                  "body TEXT NOT NULL, result TEXT, trace TEXT NOT NULL, deadline REAL, run_id TEXT, "
                  "fail_count INTEGER NOT NULL DEFAULT 0, superseded_by TEXT, mirror_of TEXT, "
                  "wake_once INTEGER NOT NULL DEFAULT 0, deadline_noted INTEGER NOT NULL DEFAULT 0, "
                  "waiting_since_active REAL NOT NULL DEFAULT 0, created_at REAL NOT NULL, started_at REAL, "
                  "updated_at REAL NOT NULL)")
        c.commit(); c.close()
        cols = {r["name"] for r in Store(p).db.execute("PRAGMA table_info(tickets)")}  # issue #37 이전 DB
        self.assertTrue({"progress", "progress_at"} <= cols)
        Store(p)  # 다시 열어도 문제없다


class Time(Base):
    def test_deadline_wakes_waiter_once(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "x"})
        self.e.send("/Leader", "/ST", "recall", {}, blocks=a, deadline=self.e.clock() - 1)
        self.assertIsNone(self.e.next("/Leader"))
        self.e.tick_time(1)
        self.assertEqual(self.e.next("/Leader")["id"], a)
        self.e.take("/Leader", a)
        self.assertIn("deadline_passed", [l["type"] for l in self.e.store.ticket_full(a)["log"]])

    def test_aging(self):
        t = self.e.send("/Leader", "/ST", "record", {}, priority="P3")
        self.e.tick_time(self.e.cfg["aging"] + 1)
        self.assertEqual(self.e.store.ticket(t)["priority"], "P2")

    def test_tick_wakes_only_on_change(self):  # issue #267 — 할 일이 없으면 하트비트 루프를 깨우지 않는다
        calls = []
        self.e.on_change = lambda: calls.append(1)
        self.e.tick_time(1)
        self.assertEqual(calls, [])
        self.e.send("/Leader", "/ST", "record", {}, priority="P3")
        calls.clear()
        self.e.tick_time(self.e.cfg["aging"] + 1)
        self.assertTrue(calls)

    def test_timer(self):
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1s")])[1])
        self.e.store.db.execute("UPDATE timers SET next_at=0")
        self.e.tick_time(1)
        n = self.e.next("/LN")
        self.assertEqual((n["kind"], n["from_addr"], n["queue"]), ("learn", "@timer", "backlog"))

    def test_timer_skips_while_open(self):  # issue #126
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1s")])[1])
        self.e.store.db.execute("UPDATE timers SET next_at=0")
        self.e.tick_time(1)
        first = self.e.next("/LN")["id"]
        self.e.store.db.execute("UPDATE timers SET next_at=0")
        self.e.tick_time(1)
        count = lambda: self.e.store.db.execute(
            "SELECT COUNT(*) FROM tickets WHERE from_addr='@timer' AND kind='learn'").fetchone()[0]
        self.assertEqual(count(), 1)
        ev = self.e.observe("/AU", type_prefix="timer.skipped")
        self.assertEqual(ev[-1]["ticket"], first)
        self.assertGreater(self.e.store.db.execute("SELECT next_at FROM timers").fetchone()[0], 0)
        self.e.take("/LN", first)
        self.e.done("/LN", first, "ok")
        self.e.store.db.execute("UPDATE timers SET next_at=0")
        self.e.tick_time(1)
        self.assertEqual(count(), 2)

    def test_timer_skipped_twice_sends_incident_once(self):  # issue #532
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1s")])[1])
        incidents = lambda: self.e.store.db.execute(
            "SELECT data FROM tickets WHERE kind='incident' AND from_addr='@engine'").fetchall()
        tick = lambda: (self.e.store.db.execute("UPDATE timers SET next_at=0"), self.e.tick_time(1))
        tick()
        first = self.e.next("/LN")["id"]
        tick()  # 건너뜀 1번 — 아직 알리지 않는다
        self.assertEqual(len(incidents()), 0)
        tick()  # 연속 2번 → Leader에 incident
        rows = incidents()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0][0])["ticket"], first)
        tick()  # 3번째는 다시 알리지 않는다
        self.assertEqual(len(incidents()), 1)
        self.e.take("/LN", first)
        self.e.done("/LN", first, "ok")
        tick()  # 일정이 다시 돌면 세던 것을 지운다
        second = self.e.next("/LN")["id"]
        self.assertNotEqual(second, first)
        tick()
        self.assertEqual(len(incidents()), 1)
        tick()
        self.assertEqual(len(incidents()), 2)


class AuditFindings(Base):
    def test_timer_kind_only_from_timer(self):  # issue #12
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "1d")])[1])
        with self.assertRaisesRegex(TFError, "@timer만"):
            self.e.send("/Leader", "/LN", "learn", {})

    def test_au_can_read_tickets_and_events(self):  # issue #13
        t = self.e.send("/Leader", "/ST", "record", {})
        self.assertEqual(self.e.get("/AU", t)["id"], t)
        with self.assertRaisesRegex(TFError, "볼 수 없어요"):
            self.e.get("/DV", t)
        ev = self.e.observe("/AU", type_prefix="ticket.created")
        self.assertTrue(any(x.get("ticket") == t for x in ev))
        with self.assertRaisesRegex(TFError, "Leader·AU·AR만"):
            self.e.observe("/ST")

    def test_ar_reads_observations_only(self):  # issue #396 — AR은 관찰 기록을 읽기만, 다른 모듈은 그대로 거절
        t = self.e.send("/Leader", "/ST", "record", {})
        self.assertTrue(any(x.get("ticket") == t for x in self.e.observe("/AR")))
        self.assertIn("total", self.e.flow_stats("/AR"))
        self.assertIn("total", self.e.usage_report("/AR"))
        for f in (self.e.observe, self.e.flow_stats, self.e.usage_report):
            with self.assertRaisesRegex(TFError, "Leader·AU·AR만"):
                f("/DV")
        with self.assertRaisesRegex(TFError, "Leader·AU만"):
            self.e.subscribe("/AR", timeout=0)

    def test_receiver_can_read_refs(self):  # issue #343
        self.e.register(module(self.dir, "LN", ["signal"])[1])
        t = self.e.send("/Leader", "/LN", "signal", {})
        self.e.note("/LN", t, "근거 스레드")
        b = self.e.send("/Leader", "/DV", "build", {}, refs=[t])
        got = self.e.get("/DV", t)
        self.assertEqual(got["id"], t)
        self.assertTrue(any("근거 스레드" in (x.get("text") or "") for x in got["thread"]))
        with self.assertRaisesRegex(TFError, "볼 수 없어요"):  # 거꾸로(refs로 붙은 쪽이 붙인 티켓)는 안 열린다
            self.e.get("/LN", b)
        with self.assertRaises(TFError):  # 읽기만 — 쓰기는 그대로 막힌다
            self.e.note("/DV", t, "쓰기는 안 됨")

    def test_st_reads_any_ticket_but_nothing_else(self):  # issue #559
        ref = self.e.attach_put("/Leader", b"doc")
        t = self.e.send("/Leader", "/DV", "build", {})
        self.e.note("/Leader", t, "사람 지시", [ref])
        got = self.e.get("/ST", t)
        self.assertTrue(any("사람 지시" in (x.get("text") or "") for x in got["thread"]))
        with self.assertRaises(TFError):
            self.e.note("/ST", t, "쓰기는 안 됨")
        with self.assertRaisesRegex(TFError, "Leader·AU·AR만"):
            self.e.observe("/ST")
        with self.assertRaisesRegex(TFError, "이 첨부를 볼 수 없어요"):
            self.e.attach_get("/ST", ref)
        self.e.cfg["librarian"] = None  # 역할을 비우면 다른 모듈과 같다
        with self.assertRaisesRegex(TFError, "볼 수 없어요"):
            self.e.get("/ST", t)


class Human(Base):
    def test_human_answers_unblock(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "결정해줘"})
        self.e.take("/Leader", a)
        d = self.e.send("/Leader", "@up", "decision", {"question": "q"}, blocks=a)
        self.assertEqual([x["id"] for x in self.e.queue("@outer")], [d])
        self.e.done("@outer", d, "채택")
        self.assertEqual(self.e.next("/Leader")["id"], a)


if __name__ == "__main__":
    unittest.main()
