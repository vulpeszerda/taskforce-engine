"""실제 claude 에이전트 모듈(SDK) — 구독 사용량을 쓰므로 TF_TEST_CLAUDE=1일 때만 돈다."""
import os
import shutil
import sys
import threading
import time
import unittest

from taskforce.server import Service

from helpers import module, project

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(os.environ.get("TF_TEST_CLAUDE") == "1" and shutil.which("claude"), "TF_TEST_CLAUDE=1일 때만")
class ClaudeModule(unittest.TestCase):
    def setUp(self):
        os.environ["PYTHONPATH"] = REPO + os.pathsep + os.environ.get("PYTHONPATH", "")
        self.dir, self.e = project()
        md, mp = module(self.dir, "Echo", ["ask"], command=[sys.executable, "-m", "taskforce.sdk.agent_module"])
        with open(os.path.join(md, "MODULE.md"), "w") as f:
            f.write("너는 Echo 모듈이다. ask 티켓의 body.question에 한 문장으로 답하고, 그 답을 결과로 tf done 한다.\n")
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.2, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        self.stop = True
        self.svc._changed()
        self.th.join(5)

    def test_agent_answers_via_tf(self):
        t = self.e.send("@outer", "/Echo", "ask", {"question": "2 더하기 3은?"}, _trusted=True)
        end = time.time() + 240
        while time.time() < end and self.e.store.ticket(t)["status"] != "done":
            time.sleep(1)
        tk = self.e.store.ticket(t)
        if tk["status"] != "done":
            d = os.path.join(self.e.dir, "runs")
            for f in sorted(os.listdir(d)):
                print(f, open(os.path.join(d, f)).read()[-1500:])
        self.assertEqual(tk["status"], "done")
        self.assertIn("5", tk["result"])
        q = "SELECT status, summary FROM runs WHERE module='Echo' ORDER BY id DESC"
        end = time.time() + 60
        while time.time() < end and self.e.store.db.execute(q).fetchone()["status"] == "running":
            time.sleep(0.5)
        run = self.e.store.db.execute(q).fetchone()
        print("결과:", tk["result"], "| 요약:", run["summary"])
        self.assertEqual(run["status"], "ok")
        self.assertIn("usage", run["summary"])


if __name__ == "__main__":
    unittest.main()
