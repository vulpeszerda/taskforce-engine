"""tf await(issue #330) — 긴 비LLM 명령을 내장 스크립트 워커 @await에게 맡기고 티켓은 블로커로 쉰다.
끝나면 결과(--then·exit·queued_s·run_s·log_tail)로 깨우고, 그룹마다 층 [await.groups] 동시 수를 지키고,
엔진 재시작은 기다리지 않으며(lost → todo로 다시, 자동 업그레이드만 30분까지 기다림), 스크립트 모듈 템플릿은 아는 op만 처리한다."""
import json
import os
import sys
import time
import unittest

from helpers import module, project, script
from taskforce.core import AWAIT_ADDR, TFError
from taskforce.runner import Runner
from taskforce.sdk import script_module


def _wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Base(unittest.TestCase):
    def setUp(self):
        self.d, self.e = project()
        self.home = module(self.d, "A", ["ask"])[0]
        self.e.register(os.path.join(self.home, "module.toml"))
        self.r = Runner(self.e, "unix:/nonexistent")

    def tearDown(self):
        self.r.shutdown(grace=0.5)

    def doing(self):
        tid = self.e.send("/Leader", "/A", "ask", title="빌드해 줘", body="빌드")
        self.e.take("/A", tid)
        return tid

    def finish(self, aw):
        self.r.dispatch()
        self.assertTrue(_wait(lambda: (self.r.poll() or True) and
                              self.e.store.ticket(aw)["status"] in ("done", "dropped")))
        return self.e.store.ticket(aw)

    def resolved(self, tid):
        return [x for x in self.e.store.ticket_full(tid)["log"] if x["type"] == "blocker_resolved"]


class Await(Base):
    def test_runs_and_wakes_with_result(self):
        tid = self.doing()
        aw = self.e.await_("/A", tid, ["sh", "-c", "echo hello; pwd"], then="결과 보고 PR 올리기")
        self.assertTrue(aw.split(".")[-1].startswith("AW-"))
        self.assertEqual(self.e.store.ticket(tid)["status"], "todo")
        self.assertEqual(self.e.work_count("A"), 0)  # 쉬는 중 — 깨우지 않는다
        t = self.finish(aw)
        self.assertEqual(t["status"], "done")
        res = t["result"]
        self.assertTrue(res.startswith("깨어나면 할 일: 결과 보고 PR 올리기\n"))
        for s in ("- exit: 0", "- queued_s: ", "- run_s: ", "hello", os.path.realpath(self.home)):
            self.assertIn(s, res)
        self.assertEqual(self.resolved(tid)[0]["data"]["result"], res)
        self.assertEqual(self.e.work_count("A"), 1)  # 결과와 함께 다시 꺼낼 수 있다
        self.assertEqual(self.e.store.db.execute("SELECT mode, status FROM runs WHERE module=?",
                                                 (AWAIT_ADDR,)).fetchone()[:], ("await", "ok"))

    def test_failure_and_timeout_drop_but_wake(self):
        tid = self.doing()
        t = self.finish(self.e.await_("/A", tid, ["sh", "-c", "echo boom; exit 3"]))
        self.assertEqual(t["status"], "dropped")
        self.assertIn("- exit: 3", t["result"])
        self.assertIn("boom", t["result"])
        self.e.take("/A", tid)
        t = self.finish(self.e.await_("/A", tid, ["sleep", "5"], timeout="0.3s"))
        self.assertEqual(t["status"], "dropped")
        self.assertIn("실행 시간 제한을 넘겨 끊었어요", t["result"])
        self.assertEqual(len(self.resolved(tid)), 2)

    def test_missing_command_drops(self):
        t = self.finish(self.e.await_("/A", self.doing(), ["./no-such-command"]))
        self.assertEqual(t["status"], "dropped")
        self.assertIn("- exit: 127", t["result"])

    def test_long_log_is_attached(self):
        tid = self.doing()
        t = self.finish(self.e.await_("/A", tid, [sys.executable, "-c", "for i in range(100): print('line', i)"]))
        self.assertIn("line 99", t["result"])
        self.assertNotIn("line 10\n", t["result"])
        atts = self.resolved(tid)[0]["data"]["attachments"]
        self.assertEqual(len(atts), 1)
        self.assertIn(b"line 0\n", self.e.attach_get("/A", atts[0]))

    def test_cwd_inside_home(self):
        sub = os.path.join(self.home, "work")
        os.makedirs(sub)
        t = self.finish(self.e.await_("/A", self.doing(), ["pwd"], cwd=sub))
        self.assertIn(os.path.realpath(sub), t["result"])

    def test_rejects(self):
        tid = self.e.send("/Leader", "/A", "ask", title="빌드해 줘", body="빌드")
        with self.assertRaisesRegex(TFError, "doing"):
            self.e.await_("/A", tid, ["true"])
        self.e.take("/A", tid)
        with self.assertRaisesRegex(TFError, "주인"):
            self.e.await_("/Leader", tid, ["true"])
        with self.assertRaisesRegex(TFError, "모듈 홈 안"):
            self.e.await_("/A", tid, ["true"], cwd=self.d)
        with self.assertRaisesRegex(TFError, "명령"):
            self.e.await_("/A", tid, [])
        with self.assertRaisesRegex(TFError, "timeout"):
            self.e.await_("/A", tid, ["true"], timeout="soon")
        with self.assertRaisesRegex(TFError, "모듈만"):
            self.e.await_("@outer", tid, ["true"])

    def test_rejects_tf_inside_command(self):
        # issue #374 — 명령엔 토큰이 없어 tf가 늘 거절된다. 맡길 때 막고 tf block을 안내한다
        tid = self.doing()
        loop = "until tf show T-1 | grep -q done; do sleep 60; done"
        for cmd in (["tf", "show", "T-1"], ["/x/.venv/bin/tf", "show", "T-1"], ["sh", "-c", loop],
                    ["bash", "-lc", "make && tf done T-1 ok"], ["sh", "-c", "echo $(tf show T-1)"]):
            with self.assertRaisesRegex(TFError, "tf block"):
                self.e.await_("/A", tid, cmd)
        for cmd in (["sh", "-c", "python3 tools/engine-fix.py test 374"], ["grep", "tf ", "notes.md"],
                    ["sh", "-c", "cd tftf && make"]):
            self.e.await_("/A", self.doing(), cmd)  # tf를 부르지 않는 명령은 그대로 맡는다

    def test_tf_call_ends_await_at_once(self):
        # issue #374 — 1로 못 잡은 tf 호출(여기선 파이썬으로 부름)은 폴링 루프째 바로 실패로 끝낸다
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        call = (f"import sys; sys.path.insert(0, {root!r}); from taskforce.cli import tf_main; "
                "sys.exit(tf_main(['show', 'T-1']))")
        script = f"until {sys.executable} -c \"{call}\"; do sleep 0.1; done"
        t = self.finish(self.e.await_("/A", self.doing(), ["sh", "-c", script], timeout="20s"))
        self.assertEqual(t["status"], "dropped")
        self.assertIn("tf block", t["result"])
        self.assertNotIn("실행 시간 제한", t["result"])

    def test_tf_call_reason_kept_when_stderr_swallowed(self):
        # issue #510 — 스크립트가 tf의 오류 출력을 삼켜도 끝낸 이유가 log_tail에 남는다(exit -15만 남지 않게)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        call = (f"import sys; sys.path.insert(0, {root!r}); from taskforce.cli import tf_main; "
                "sys.exit(tf_main(['show', 'T-1']))")
        script = f"echo start; until {sys.executable} -c \"{call}\" 2>/dev/null; do sleep 0.1; done"
        t = self.finish(self.e.await_("/A", self.doing(), ["sh", "-c", script], timeout="20s"))
        self.assertEqual(t["status"], "dropped")
        self.assertIn("start", t["result"])
        self.assertIn("tf await 명령 안에서는 tf를 못 써요", t["result"])
        self.assertIn("tf show", t["result"])


class Groups(Base):
    def test_group_limit_and_ungrouped(self):
        self.e.cfg["await_groups"] = {"gradle": 2}
        hold = ["sh", "-c", "while [ ! -f go ]; do sleep 0.05; done"]
        ids = [self.e.await_("/A", self.doing(), hold, group=g) for g in ("gradle", "gradle", "gradle", "emu", "emu")]
        free = self.e.await_("/A", self.doing(), hold)
        self.r.dispatch()
        running = {p["await"] for p in self.r.procs.values()}
        self.assertEqual(running, {ids[0], ids[1], ids[3], free})  # gradle 2 · 설정에 없는 emu는 1 · 그룹 없음은 바로
        self.r.dispatch()
        self.assertEqual(len(self.r.procs), 4)
        open(os.path.join(self.home, "go"), "w").close()
        self.assertTrue(_wait(lambda: (self.r.poll() or self.r.dispatch() or True) and
                              all(self.e.store.ticket(a)["status"] == "done" for a in ids + [free])))

    def test_bad_config(self):
        with open(os.path.join(self.d, ".taskforce", "config.toml"), "a") as f:
            f.write('\n[await.groups]\ngradle = 0\n')
        with self.assertRaisesRegex(TFError, "await.groups"):
            type(self.e)(self.d)


class Restart(Base):
    def test_restart_does_not_wait_and_reruns(self):
        tid = self.doing()
        aw = self.e.await_("/A", tid, ["sh", "-c", "echo run >> count; sleep 30"])
        self.r.dispatch()
        self.assertEqual(len(self.r.procs), 1)
        self.assertEqual(self.r.oneshot_running(), 0)  # 재시작을 막지 않는다
        count = os.path.join(self.home, "count")
        self.assertTrue(_wait(lambda: os.path.exists(count)))
        self.r.shutdown(grace=0.5)
        self.r.procs.clear()
        r2 = Runner(self.e, "unix:/nonexistent")
        r2.recover()
        self.assertEqual(self.e.store.ticket(aw)["status"], "todo")
        self.assertEqual(self.e.store.ticket(tid)["status"], "todo")
        try:
            r2.dispatch()
            self.assertEqual({p["await"] for p in r2.procs.values()}, {aw})
            self.assertTrue(_wait(lambda: open(count).read().count("run") == 2))
        finally:
            r2.shutdown(grace=0.5)

    def running_await(self):
        """go 파일이 생길 때까지 도는 await 하나와, 테스트가 옮기는 시계."""
        now = [time.time()]
        self.e.clock = lambda: now[0]
        aw = self.e.await_("/A", self.doing(), ["sh", "-c", "while [ ! -f go ]; do sleep 0.05; done"], timeout="5h")
        self.r.dispatch()
        self.assertEqual(self.r.oneshot_running(), 0)  # 예약이 없으면 세지 않는다
        return aw, now

    def test_auto_upgrade_waits_until_await_ends(self):
        # issue #553 — 30분 안에 끝나면 끊지 않고, 끝나는 대로 다시 뜬다
        aw, now = self.running_await()
        self.e.request_restart("@engine", "tf a → b")
        self.assertEqual(self.r.oneshot_running(), 1)
        now[0] += self.e.RESTART_HOLD_AFTER - 60
        self.assertEqual(self.r.oneshot_running(), 1)
        self.assertFalse(self.e.restart_holding())  # 그동안 새 실행은 계속 시작한다
        open(os.path.join(self.home, "go"), "w").close()
        self.assertEqual(self.finish(aw)["status"], "done")
        self.assertEqual(self.r.oneshot_running(), 0)

    def test_auto_upgrade_wait_is_capped_once(self):
        # issue #553 — 30분을 넘기면 기다리지 않고, 40분 주기가 되풀이돼도 다시 기다리지 않는다
        _, now = self.running_await()
        self.e.request_restart("@engine", "tf a → b")
        self.assertEqual(self.r.oneshot_running(), 1)
        now[0] += self.e.RESTART_HOLD_AFTER
        self.assertEqual(self.r.oneshot_running(), 0)
        now[0] += self.e.RESTART_DRAIN_MAX  # 새 실행을 다시 띄우는 두 번째 주기
        self.assertFalse(self.e.restart_holding())
        self.assertEqual(self.r.oneshot_running(), 0)

    def test_requested_restart_does_not_wait(self):
        # issue #553 — 사람·Leader가 부른 재시작은 자동 업그레이드 예약을 덮어써도 기다리지 않는다
        self.running_await()
        self.e.request_restart("@engine", "tf a → b")
        for by in ("@outer", "/Leader"):
            self.e.request_restart(by, "지금")
            self.assertEqual(self.r.oneshot_running(), 0)

    def restart(self, aw, clock_skip):
        self.r.shutdown(grace=0.5)
        self.r.procs.clear()
        now = self.e.clock()
        self.e.clock = lambda: now + clock_skip  # 엔진이 꺼져 있던 동안 시간이 흐름
        r2 = Runner(self.e, "unix:/nonexistent")
        r2.recover()
        r2.dispatch()
        return r2

    def test_restart_keeps_original_deadline(self):
        """다시 시작된 명령은 처음 시작 시각·지난 시간·재시작 횟수를 받고, 순수 sleep은 남은 만큼만 잔다(issue #428)."""
        tid = self.doing()
        aw = self.e.await_("/A", tid, ["sh", "-c", "env | grep ^TF_AWAIT_ | sort > env.txt; sleep 30"])
        self.r.dispatch()
        env_txt = os.path.join(self.home, "env.txt")
        self.assertTrue(_wait(lambda: os.path.exists(env_txt) and "RESTARTS" in open(env_txt).read()))
        self.assertIn("TF_AWAIT_RESTARTS=0", open(env_txt).read())
        os.remove(env_txt)
        r2 = self.restart(aw, 100)
        try:
            self.assertTrue(_wait(lambda: os.path.exists(env_txt) and "RESTARTS" in open(env_txt).read()))
            got = open(env_txt).read()
            self.assertIn("TF_AWAIT_RESTARTS=1", got)
            self.assertGreaterEqual(int(got.split("TF_AWAIT_ELAPSED=")[1].split()[0]), 100)
            self.assertIn("다시 시작함(1번째)", json.dumps(self.e.store.ticket_full(aw), ensure_ascii=False))
        finally:
            r2.shutdown(grace=0.5)

    def test_restart_shortens_plain_sleep(self):
        tid = self.doing()
        aw = self.e.await_("/A", tid, ["sleep", "1000"])
        self.r.dispatch()
        r2 = self.restart(aw, 1000)
        try:
            self.assertEqual([p["command"] for p in r2.procs.values()], [["sleep", "0"]])
            self.assertTrue(_wait(lambda: (r2.poll() or True) and self.e.store.ticket(aw)["status"] == "done"))
            self.assertIn("- restarts: 1", self.e.store.ticket(aw)["result"])
            self.assertIsNone(self.e.store.meta_get(f"await_start:{aw}"))
        finally:
            r2.shutdown(grace=0.5)


class Slots(Base):
    """issue #462 — await는 실행 자리를 쓰지 않고, await끼리는 같은 값의 상한을 따로 지킨다."""
    def test_full_awaits_do_not_block_runs(self):
        script(self.home, "run", "#!/bin/sh\nwhile [ ! -f go ]; do sleep 0.05; done\n")
        self.e.cfg["max_concurrency"] = 2
        ids = [self.e.await_("/A", self.doing(), ["sleep", "30"]) for _ in range(3)]
        self.r.dispatch()
        self.assertEqual({p.get("await") for p in self.r.procs.values()}, set(ids[:2]))  # await 상한 2
        self.e.send("/Leader", "/A", "ask", title="새 일", body="새 일")
        self.r.dispatch()
        self.assertEqual(self.r.running_count("A"), 1)  # await가 상한만큼 떠 있어도 실행은 시작된다
        self.assertEqual(self.r._slots(), (1, 2))


class Cancel(Base):
    """issue #462 — 도는 await를 취소하면 명령과 자식이 끝나고, 기다리던 티켓이 취소를 알고 깨어난다."""
    def start(self):
        tid = self.doing()
        aw = self.e.await_("/A", tid, ["sh", "-c", "sleep 60 & echo $! > child; wait"])
        self.r.dispatch()
        child = os.path.join(self.home, "child")
        self.assertTrue(_wait(lambda: os.path.exists(child) and open(child).read().strip()))
        return tid, aw, int(open(child).read())

    def alive(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def test_cancel_running(self):
        tid, aw, child = self.start()
        self.assertTrue(self.alive(child))
        self.e.cancel("/A", aw, "이제 필요 없음")
        self.r.poll()
        self.assertEqual(self.r.procs, {})
        self.assertTrue(_wait(lambda: not self.alive(child)))
        t = self.e.store.ticket(aw)
        self.assertEqual(t["status"], "cancelled")
        self.assertIn("/A가 취소함: 이제 필요 없음", t["result"])
        self.assertEqual([x["data"]["outcome"] for x in self.resolved(tid)], ["cancelled"])
        self.assertEqual(self.e.work_count("A"), 1)
        self.assertIsNone(self.e.store.meta_get(f"await_start:{aw}"))

    def test_cancel_then_restart_does_not_rerun(self):
        tid, aw, child = self.start()
        self.e.cancel("/A", aw)
        self.r.shutdown(grace=0.5)
        self.r.procs.clear()
        os.remove(os.path.join(self.home, "child"))
        r2 = Runner(self.e, "unix:/nonexistent")
        r2.recover()
        try:
            r2.dispatch()
            self.assertEqual([p for p in r2.procs.values() if p.get("await")], [])
        finally:
            r2.shutdown(grace=0.5)
        self.assertEqual(self.e.store.ticket(aw)["status"], "cancelled")
        self.assertFalse(os.path.exists(os.path.join(self.home, "child")))
        self.assertEqual([x["data"]["outcome"] for x in self.resolved(tid)], ["cancelled"])
        self.assertIsNone(self.e.store.meta_get(f"await_start:{aw}"))

    def test_module_ticket_is_still_only_requested(self):
        tid = self.doing()
        self.e.cancel("/Leader", tid)
        self.r.poll()
        self.assertEqual(self.e.store.ticket(tid)["status"], "doing")


class Cli(unittest.TestCase):
    def test_args_after_double_dash_go_to_command(self):
        from unittest import mock
        from taskforce import cli
        for argv, cmd in ((["--group", "gradle", "--then", "PR 올리기", "--", "./gradlew", "-q", "--info"],
                           ["./gradlew", "-q", "--info"]),
                          (["--", "sh", "-c", "a && b"], ["sh", "-c", "a && b"]),
                          (["make"], ["make"])):
            with mock.patch.object(cli, "Client") as C, mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                C.return_value.call.return_value = "AW-1"
                self.assertEqual(cli.tf_main(["await", "A-1", *argv]), 0)
                op, kw = C.return_value.call.call_args
                self.assertEqual((op[0], kw["id"], kw["command"]), ("await", "A-1", cmd))
        self.assertEqual((kw["group"], kw["timeout"], kw["cwd"]), (None, None, os.getcwd()))


class FakeClient:
    def __init__(self, tickets):
        self.tickets, self.calls = list(tickets), []

    def call(self, op, **kw):
        if op == "claim":
            return self.tickets.pop(0) if self.tickets else None
        self.calls.append((op, kw))


class ScriptModule(unittest.TestCase):
    def test_ops(self):
        c = FakeClient([{"id": "X-1", "data": {"op": "build", "n": 2}}, {"id": "X-2", "data": {"op": "nope"}},
                        {"id": "X-3", "data": {"op": "boom"}}, {"id": "X-4", "data": {"op": "bad"}}])
        ops = {"build": lambda d: {"ok": True, "n": d["n"] * 2}, "boom": lambda d: 1 / 0, "bad": lambda d: {"ok": False}}
        self.assertEqual(script_module.serve(ops, client=c), 0)
        (o1, k1), (o2, k2), (o3, k3), (o4, k4) = c.calls
        self.assertEqual((o1, k1["id"]), ("done", "X-1"))
        self.assertTrue(k1["result"].startswith("op build 성공"))
        self.assertEqual(json.loads(k1["result"].split("```json\n")[1].split("\n```")[0]), {"ok": True, "n": 4})
        self.assertEqual(o2, "drop")
        self.assertIn("모르는 op 'nope'", k2["reason"])
        self.assertEqual(o3, "drop")
        self.assertIn("ZeroDivisionError", k3["reason"])
        self.assertEqual(o4, "drop")
        self.assertTrue(k4["reason"].startswith("op bad 실패"))

    def test_sh(self):
        r = script_module.sh(["sh", "-c", "echo hi; exit 2"])
        self.assertEqual((r["exit"], r["log_tail"]), (2, "hi"))
        r = script_module.sh(["sleep", "5"], timeout=0.2)
        self.assertIsNone(r["exit"])
        self.assertIn("제한 시간", r["log_tail"])


if __name__ == "__main__":
    unittest.main()
