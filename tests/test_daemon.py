"""daemon 모드 — 상주하며 wait로 일을 기다리고, 생존 신호가 끊기면 죽은 것으로 처리(issue #1)."""
import os
import sys
import threading
import time
import unittest

from taskforce.core import Engine
from taskforce.server import Service

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

WORKER = f"""
#!{sys.executable}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
while True:
    t = c.call("wait", timeout=1)
    if t:
        c.call("take", id=t["id"])
        c.call("done", id=t["id"], result="daemon 처리")
"""

SILENT = """
#!/bin/bash
sleep 600
"""


class Daemon(unittest.TestCase):
    def setUp(self):
        self.dir, _ = project()
        # 생존 확인 창을 1초로 줄이는 건 끊김을 보는 시험에서만 — W는 wait(timeout=1)마다 신호를 보내 간격이 1초를 넘을 수 있어
        # 부하 때 산 daemon도 잃은 것으로 보고 다시 띄운다(issue #323)
        if self._testMethodName == "test_silent_daemon_is_lost_then_paused":
            cfg = os.path.join(self.dir, ".taskforce", "config.toml")
            with open(cfg) as f:
                text = f.read().replace('alive_interval = "60s"', 'alive_interval = "1s"').replace("alive_misses = 3", "alive_misses = 1")
            with open(cfg, "w") as f:
                f.write(text)
        self.e = Engine(self.dir)
        md, mp = module(self.dir, "W", ["job"], mode="daemon")
        script(md, "run", WORKER)
        self.e.register(mp)
        md, mp = module(self.dir, "Silent", ["job"], mode="daemon")
        script(md, "run", SILENT)
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.05, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        self.stop = True
        self.svc._changed()
        self.th.join(5)

    def wait(self, cond, secs=15):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_daemon_waits_and_handles(self):
        t = self.e.send("@outer", "/W", "job", {}, _trusted=True)
        self.assertTrue(self.wait(lambda: self.e.store.ticket(t)["status"] == "done"))
        self.assertEqual(self.e.store.ticket(t)["result"], "daemon 처리")
        n = self.e.store.db.execute("SELECT COUNT(*) FROM runs WHERE module='W'").fetchone()[0]
        self.assertEqual(n, 1)  # 한 번 띄워 계속 씀

    def test_silent_daemon_is_lost_then_paused(self):
        self.assertTrue(self.wait(lambda: self.e.store.meta_get("paused:Silent", False), 20))
        with open(self.e.events_path) as f:
            self.assertIn("생존 신호 끊김", f.read())


if __name__ == "__main__":
    unittest.main()
