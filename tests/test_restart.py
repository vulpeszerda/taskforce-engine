"""엔진 재시작 요청(issue #33) — 도는 실행이 끝난 뒤에만 다시 뜨고, 다시 뜬 뒤 티켓·일정이 그대로다."""
import json
import os
import signal
import subprocess
import sys
import time
import unittest

from helpers import module, project, script
from taskforce.core import TFError
from taskforce.runner import Runner

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 등록 담당(DV): 티켓을 잡고 재시작을 요청한 뒤, 테스트가 go 파일을 만들 때까지 끝나지 않는다.
REGISTRAR = f"""
#!{sys.executable}
import os, sys, time; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
t = c.call("next")
c.call("take", id=t["id"])
c.call("restart", reason="PR 반영")
open("requested", "w").write("1")
while not os.path.exists("go"):
    time.sleep(0.05)
c.call("done", id=t["id"], result="ok")
"""

# 일반 모듈: 받은 티켓을 끝내고 기록을 남긴다.
WORKER = f"""
#!{sys.executable}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
while (t := c.call("next")):
    c.call("take", id=t["id"])
    c.call("done", id=t["id"], result="ok")
    open("worked", "a").write(t["id"] + "\\n")
"""


def _events(d):
    p = os.path.join(d, ".taskforce", "events.jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def _types(d):
    return [ev["type"] for ev in _events(d)]


def _wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class RestartRequest(unittest.TestCase):
    def test_only_registrar_leader_or_human(self):
        d, e = project()
        for mid in ("DV", "Leader", "X"):
            e.register(module(d, mid, ["ask"])[1])
        with self.assertRaises(TFError):
            e.request_restart("/X", "아무나")
        self.assertIsNone(e.restart_request())
        r = e.request_restart("/DV", "PR #1 반영")
        self.assertEqual((r["restart"], r["by"], r["reason"]), ("pending", "/DV", "PR #1 반영"))
        e.request_restart("/Leader")
        e.request_restart("@outer")
        self.assertEqual(_types(d).count("engine.restart_requested"), 3)

    def test_no_new_runs_while_pending(self):
        d, e = project()
        md, mp = module(d, "M", ["ask"])
        script(md, "run", "#!/bin/sh\nexit 0\n")
        e.register(mp)
        e.send("@outer", "/M", "ask", {}, _trusted=True)
        r = Runner(e, "unix:/nonexistent")
        e.request_restart("@outer", "x")
        r.dispatch()
        self.assertEqual(r.procs, {})
        e.clear_restart()
        r.dispatch()
        self.assertEqual(len(r.procs), 1)
        _wait(lambda: (r.poll() or True) and not r.procs)

    def test_auto_upgrade_keeps_dispatching_until_hold(self):
        """자동 업그레이드 재시작은 RESTART_HOLD_AFTER 동안 새 실행을 띄우고, 넘으면 멈춘다(issue #227)."""
        d, e = project()
        now = [time.time()]
        e.clock = lambda: now[0]
        md, mp = module(d, "M", ["ask"])
        script(md, "run", "#!/bin/sh\nexit 0\n")
        e.register(mp)
        e.request_restart("@engine", "tf a → b")
        self.assertFalse(e.restart_holding())
        e.send("@outer", "/M", "ask", {}, _trusted=True)
        r = Runner(e, "unix:/nonexistent")
        r.dispatch()
        self.assertEqual(len(r.procs), 1)
        _wait(lambda: (r.poll() or True) and not r.procs)
        now[0] += e.RESTART_HOLD_AFTER
        self.assertTrue(e.restart_holding())
        now[0] += e.RESTART_DRAIN_MAX  # 비우기 상한을 넘기면 다시 띄운다 — 긴 실행 하나가 층을 막지 않게(issue #312)
        self.assertFalse(e.restart_holding())
        now[0] += e.RESTART_HOLD_AFTER  # 그리고 다음 비우기 구간
        self.assertTrue(e.restart_holding())
        now[0] -= 2 * e.RESTART_HOLD_AFTER + e.RESTART_DRAIN_MAX
        e.request_restart("/DV", "PR 반영")  # 사람·등록 담당의 재시작은 바로 멈춘다
        now[0] -= e.RESTART_HOLD_AFTER
        self.assertTrue(e.restart_holding())


class RestartFlow(unittest.TestCase):
    def test_restarts_after_running_ends_and_keeps_state(self):
        d, e = project()
        dv, dvp = module(d, "DV", ["ask"])
        script(dv, "run", REGISTRAR)
        w, wp = module(d, "W", ["ask"], timers=[("tick", "1h")])
        script(w, "run", WORKER)
        e.register(dvp)
        e.register(wp)
        t_dv = e.send("@outer", "/DV", "ask", {}, _trusted=True)
        env = dict(os.environ, PYTHONPATH=REPO)
        eng = subprocess.Popen([sys.executable, "-c", "from taskforce.cli import engine_main; engine_main()",
                                "run", d, "--beat", "0.2"], env=env, start_new_session=True)
        try:
            self.assertTrue(_wait(lambda: os.path.exists(os.path.join(dv, "requested"))))
            t_w = e.send("@outer", "/W", "ask", {}, _trusted=True)  # 예약 중에 온 티켓은 쌓이기만 한다
            time.sleep(1.0)
            self.assertFalse(os.path.exists(os.path.join(w, "worked")))
            self.assertNotIn("engine.restarting", _types(d))
            self.assertIsNone(eng.poll())

            open(os.path.join(dv, "go"), "w").close()  # 요청한 실행이 끝난다 → 그때 다시 뜬다
            self.assertTrue(_wait(lambda: _types(d).count("engine.started") >= 2))
            ts = _types(d)
            self.assertLess(ts.index("run.ended"), ts.index("engine.restarting"))
            self.assertNotIn("engine.stopped", ts)
            ev = [x for x in _events(d) if x["type"] == "engine.restarting"][0]
            self.assertEqual((ev["by"], ev["reason"]), ("/DV", "PR 반영"))
            self.assertIsNone(eng.poll())  # 같은 프로세스가 os.execv로 다시 떴다

            self.assertTrue(_wait(lambda: os.path.exists(os.path.join(w, "worked"))))
            self.assertEqual(e.store.ticket(t_dv)["status"], "done")
            self.assertEqual(e.store.ticket(t_w)["status"], "done")
            self.assertEqual([r["name"] for r in e.store.db.execute("SELECT name FROM timers WHERE module='W'")],
                             ["tick"])
            self.assertIsNone(e.restart_request())

            eng.send_signal(signal.SIGTERM)
            self.assertEqual(eng.wait(timeout=15), 0)
        finally:
            if eng.poll() is None:
                os.killpg(eng.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
