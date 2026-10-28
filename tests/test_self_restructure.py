"""모듈이 자기 홈(= 모듈 디렉터리)을 고쳐 스스로 내부 구조를 바꾼다 — 다시 등록 없이.

1) 처음엔 단일 oneshot 스크립트. 첫 job을 처리하면서 자기 홈에 안쪽 층(inner.toml + 안쪽 Leader)을 쓰고
   module.toml의 run을 연결부(daemon)로 바꾼다.
2) 다음 job부터는 안쪽 층이 처리한다 — 바깥에서 보면 받는 종류도 주소도 그대로.
3) 계약(accepts)을 홈에서 바꾸면 반영되지 않고 Leader에 incident가 간다.
"""
import os
import sys
import threading
import time
import unittest

from taskforce.server import Service

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

RESTRUCTURE = f'''
#!{PY}
import os, sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
home = os.environ["TF_HOME"]
c = Client(); t = c.call("next")
if not t: sys.exit(0)
c.call("take", id=t["id"])
# 안쪽 층을 홈에 만든다
il = os.path.join(home, "inner-mods", "Leader"); os.makedirs(il, exist_ok=True)
open(os.path.join(il, "module.toml"), "w").write('interface = "taskforce/1"\\nid = "Leader"\\n[run]\\ncommand = ["./run"]\\n[[accepts]]\\nkind = "job"\\n')
open(os.path.join(il, "run"), "w").write("""#!{PY}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client(); t = c.call("next")
if t:
    c.call("take", id=t["id"]); c.call("done", id=t["id"], result="안쪽 층이 처리")
""")
os.chmod(os.path.join(il, "run"), 0o755)
open(os.path.join(home, "inner.toml"), "w").write('modules = ["inner-mods/Leader/module.toml"]\\nbeat = 0.1\\nsync = 0.1\\n')
# 자기 실행 방식을 연결부로 바꾼다(내부 변경 — 다시 등록 없음)
m = open(os.path.join(home, "module.toml")).read()
m = m.replace('command = ["./run"]', 'command = ["{PY}", "-m", "taskforce.bridge"]').replace('mode = "oneshot"', 'mode = "daemon"')
open(os.path.join(home, "module.toml"), "w").write(m)
c.call("done", id=t["id"], result="단일 스크립트가 처리하고 안쪽 층으로 바꿈")
'''

LEADER = f'''
#!{PY}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client(); t = c.call("next")
if t:
    c.call("take", id=t["id"]); c.call("done", id=t["id"], result="ok")
'''


class SelfRestructure(unittest.TestCase):
    def setUp(self):
        os.environ["PYTHONPATH"] = REPO + os.pathsep + os.environ.get("PYTHONPATH", "")
        self.dir, self.e = project()
        md, mp = module(self.dir, "Leader", ["directive", "decision", "report", "incident"])
        script(md, "run", LEADER)
        self.e.register(mp)
        self.md, mp = module(self.dir, "M", ["job"])
        script(self.md, "run", RESTRUCTURE)
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.05, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        self.stop = True
        self.svc._changed()
        self.th.join(5)

    def wait(self, cond, secs=30):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_module_nests_itself(self):
        self.assertEqual(self.e.home("M"), self.md)  # 홈 = 모듈 디렉터리
        a = self.e.send("/Leader", "/M", "job", {}, _trusted=True)
        self.assertTrue(self.wait(lambda: self.e.store.ticket(a)["status"] == "done"))
        self.assertIn("안쪽 층으로 바꿈", self.e.store.ticket(a)["result"])
        b = self.e.send("/Leader", "/M", "job", {}, _trusted=True)
        self.assertTrue(self.wait(lambda: self.e.store.ticket(b)["status"] == "done"))
        self.assertEqual(self.e.store.ticket(b)["result"], "안쪽 층이 처리")
        self.assertEqual(self.e.store.module("M")["manifest"]["run"]["mode"], "daemon")
        self.assertTrue(os.path.exists(os.path.join(self.md, "inner", ".taskforce", "tickets.db")))

    def test_contract_change_is_not_applied(self):
        p = os.path.join(self.md, "module.toml")
        with open(p, "a") as f:
            f.write('\n[[accepts]]\nkind = "secret-new-kind"\n')
        self.e.refresh("M")
        self.assertNotIn("secret-new-kind", self.e.store.module("M")["manifest"]["accepts"])
        # 서비스가 켜질 때의 refresh(recover)가 같은 변경을 먼저 보고 incident를 보낼 수도 있다 — 그 커밋을 기다린다
        q = "SELECT body FROM tickets WHERE kind='incident'"
        self.assertTrue(self.wait(lambda: any("계약" in r["body"] for r in self.e.store.db.execute(q).fetchall()), 5))


if __name__ == "__main__":
    unittest.main()
