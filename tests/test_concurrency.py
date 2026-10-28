"""모듈별 동시 실행 수(issue #52, INTERFACE 7절) — [run] concurrency(기본 1)까지 띄우고, 층 전체 상한을 지키고,
같은 티켓을 두 실행이 잡지 않으며, 재시작 대기(issue #33)는 실행 수와 상관없이 그대로다."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest

from helpers import module, project, script
from taskforce import manifest as mf
from taskforce.runner import Runner

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HOLD = "#!/bin/sh\nwhile [ ! -f go ]; do sleep 0.05; done\n"  # 티켓을 잡지 않고 go 파일이 생길 때까지 떠 있다

# claim으로 하나를 쥐고, 테스트가 go-<티켓>을 만들 때까지 끝내지 않는다.
WORKER = f"""
#!{sys.executable}
import os, sys, time; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
t = c.call("claim")
if t:
    open("started-" + t["id"], "w").close()
    while not os.path.exists("go-" + t["id"]):
        time.sleep(0.05)
    c.call("done", id=t["id"], result="ok")
"""


def _wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _types(d):
    p = os.path.join(d, ".taskforce", "events.jsonl")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return [json.loads(x)["type"] for x in f if x.strip()]


class Manifest(unittest.TestCase):
    def test_default_and_value(self):
        d, _ = project()
        self.assertEqual(mf.load(module(d, "A", ["ask"])[1])["run"]["concurrency"], 1)
        self.assertEqual(mf.load(module(d, "B", ["ask"], concurrency=3)[1])["run"]["concurrency"], 3)

    def test_rejects_bad_values(self):
        d, _ = project()
        for i, v in enumerate(("0", "-1", '"2"', "true", "1.5")):
            with self.assertRaises(mf.ManifestError, msg=v):
                mf.load(module(d, f"X{i}", ["ask"], concurrency=v)[1])

    def test_daemon_only_one(self):
        d, _ = project()
        self.assertEqual(mf.load(module(d, "D1", ["ask"], mode="daemon", concurrency=1)[1])["run"]["concurrency"], 1)
        with self.assertRaises(mf.ManifestError):
            mf.load(module(d, "D2", ["ask"], mode="daemon", concurrency=2)[1])

    def test_directory_shows_value(self):
        d, e = project()
        e.register(module(d, "A", ["ask"])[1])
        e.register(module(d, "B", ["ask"], concurrency=2)[1])
        self.assertEqual({x["address"]: x["concurrency"] for x in e.directory()}, {"/A": 1, "/B": 2})


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.runners = []

    def tearDown(self):
        for r in self.runners:
            for p in r.procs.values():
                open(os.path.join(r.e.home(p["module"]), "go"), "w").close()
            _wait(lambda: (r.poll() or True) and not r.procs)

    def _setup(self, mods, tickets):
        d, e = project()
        for mid, conc in mods.items():
            md, mp = module(d, mid, ["ask"], concurrency=conc)
            script(md, "run", HOLD)
            e.register(mp)
        for mid, n in tickets.items():
            for _ in range(n):
                e.send("@outer", "/" + mid, "ask", {}, _trusted=True)
        r = Runner(e, "unix:/nonexistent")
        self.runners.append(r)
        return d, e, r

    def test_default_is_one(self):
        _, _, r = self._setup({"M": None}, {"M": 3})
        r.dispatch()
        r.dispatch()
        self.assertEqual(r.running_count("M"), 1)

    def test_up_to_concurrency(self):
        _, _, r = self._setup({"M": 2}, {"M": 3})
        r.dispatch()
        self.assertEqual(r.running_count("M"), 2)
        r.dispatch()
        self.assertEqual(r.running_count("M"), 2)

    def test_no_idle_runs_beyond_work(self):
        _, _, r = self._setup({"M": 3}, {"M": 1})
        r.dispatch()
        r.dispatch()
        self.assertEqual(r.running_count("M"), 1)  # 티켓 1개 — 실행을 하나만

    def test_layer_cap(self):
        _, e, r = self._setup({"A": 3, "B": 3}, {"A": 3, "B": 3})
        e.cfg["max_concurrency"] = 4
        r.dispatch()
        self.assertEqual(len(r.procs), 4)
        self.assertEqual((r.running_count("A"), r.running_count("B")), (3, 1))

    def test_concurrency_change_in_home_applies(self):
        d, e, r = self._setup({"M": None}, {"M": 3})
        r.dispatch()
        self.assertEqual(r.running_count("M"), 1)
        md, _ = module(d, "M", ["ask"], concurrency=3)  # 홈에서 내부(run)를 바꿈 — 다음 깨울 때 반영
        e.refresh("M")
        r.dispatch()
        self.assertEqual(r.running_count("M"), 3)


class Claim(unittest.TestCase):
    def test_one_ticket_one_claimer(self):
        d, e = project()
        e.register(module(d, "M", ["ask"], concurrency=4)[1])
        tid = e.send("@outer", "/M", "ask", {}, _trusted=True)
        got, errs = [], []
        go = threading.Event()

        def grab(i):
            go.wait()
            try:
                got.append(e.claim("/M", run_id=f"R{i}"))
            except Exception as ex:  # noqa: BLE001
                errs.append(ex)

        ts = [threading.Thread(target=grab, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        go.set()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        held = [t for t in got if t]
        self.assertEqual(len(held), 1)
        self.assertEqual(held[0]["id"], tid)
        self.assertEqual(e.store.ticket(tid)["status"], "doing")
        self.assertIsNone(e.claim("/M"))


class EngineFlow(unittest.TestCase):
    def test_parallel_runs_and_restart_drain(self):
        """concurrency 2: 두 티켓을 동시에 처리하고, 재시작 예약 중에는 새 실행이 없으며,
        도는 실행이 모두 끝난 뒤에 한 번만 다시 뜬다(issue #33)."""
        d, e = project()
        md, mp = module(d, "M", ["ask"], concurrency=2)
        script(md, "run", WORKER)
        e.register(mp)
        t1 = e.send("@outer", "/M", "ask", {}, _trusted=True)
        t2 = e.send("@outer", "/M", "ask", {}, _trusted=True)
        started = lambda t: os.path.exists(os.path.join(md, "started-" + t))  # noqa: E731
        go = lambda t: open(os.path.join(md, "go-" + t), "w").close()  # noqa: E731
        env = dict(os.environ, PYTHONPATH=REPO)
        eng = subprocess.Popen([sys.executable, "-c", "from taskforce.cli import engine_main; engine_main()",
                                "run", d, "--beat", "0.2"], env=env, start_new_session=True)
        try:
            self.assertTrue(_wait(lambda: started(t1) and started(t2)))  # 둘이 동시에 돈다
            self.assertEqual({e.store.ticket(t)["run_id"] is not None for t in (t1, t2)}, {True})
            self.assertNotEqual(e.store.ticket(t1)["run_id"], e.store.ticket(t2)["run_id"])

            e.request_restart("@outer", "x")
            e.request_restart("@outer", "y")  # 예약은 한 칸 — 하나로 합쳐진다
            t3 = e.send("@outer", "/M", "ask", {}, _trusted=True)
            go(t1)
            time.sleep(1.0)
            self.assertFalse(started(t3))  # 자리가 났어도 예약 중에는 새 실행이 없다
            self.assertNotIn("engine.restarting", _types(d))  # 아직 t2가 돈다
            self.assertIsNone(eng.poll())

            go(t2)
            self.assertTrue(_wait(lambda: _types(d).count("engine.started") >= 2))
            ts = _types(d)
            self.assertEqual(ts.count("engine.restarting"), 1)
            self.assertEqual(ts.count("run.ended"), 2)
            self.assertLess(max(i for i, x in enumerate(ts) if x == "run.ended"), ts.index("engine.restarting"))

            self.assertTrue(_wait(lambda: started(t3)))  # 다시 뜬 뒤에 쌓인 티켓을 처리
            go(t3)
            self.assertTrue(_wait(lambda: e.store.ticket(t3)["status"] == "done"))
            self.assertEqual([e.store.ticket(t)["status"] for t in (t1, t2)], ["done", "done"])
            eng.send_signal(signal.SIGTERM)
            self.assertEqual(eng.wait(timeout=15), 0)
        finally:
            if eng.poll() is None:
                os.killpg(eng.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
