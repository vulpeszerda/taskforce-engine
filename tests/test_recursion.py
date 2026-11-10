"""재귀 — 구현 완료 기준 ②.

층 0: 사람 → Leader(directive) → M3에 job(블로커)
M3 = daemon 모듈 + 안쪽 층(연결부). 안쪽: 안쪽 Leader가
  ① 판단이 막혀 @up decision → 바깥에선 M3가 바깥 Leader에게 보낸 decision → 바깥 Leader가 위임 범위 안에서 승인
  ② 승인되면 안쪽 Worker(bash)에 task(블로커) → 완료
  ③ job을 done → 바깥 job done → 바깥 Leader 깨어나 사람에게 report
trace가 층을 넘어 처음부터 끝까지 이어져야 한다.
"""
import os
import shutil
import sys
import threading
import time
import unittest

from taskforce.server import Service

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable

OUTER_LEADER = f"""
#!{PY}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client(); t = c.call("next")
if not t: sys.exit(0)
c.call("take", id=t["id"])
res = [l["data"] for l in t["log"] if l["type"] == "blocker_resolved"]
if t["kind"] == "directive":
    if not res:
        c.call("send", to="/M3", kind="job", body={{"text": t["data"]["text"]}}, blocks=t["id"])
    else:
        c.call("send", to="@up", kind="report", body={{"summary": res[-1]["result"]}})
        c.call("done", id=t["id"], result="보고함")
elif t["kind"] == "decision":
    c.call("done", id=t["id"], result="승인(위임 범위 안)")
else:
    c.call("done", id=t["id"], result="ok")
"""

INNER_LEADER = f"""
#!{PY}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client(); t = c.call("next")
if not t: sys.exit(0)
c.call("take", id=t["id"])
res = [l["data"] for l in t["log"] if l["type"] == "blocker_resolved"]
if t["kind"] == "job":
    if len(res) == 0:
        c.call("send", to="@up", kind="decision", title="안쪽 일을 진행할까?", body="**진행할까?** 위임 범위 밖이에요.",
               data={{"question": "진행할까?"}}, blocks=t["id"])
    elif len(res) == 1:
        c.call("send", to="/Worker", kind="task", body={{"what": t["data"]["text"]}}, blocks=t["id"])
    else:
        c.call("done", id=t["id"], result="안쪽 처리: " + res[-1]["result"])
else:
    c.call("done", id=t["id"], result="ok")
"""

WORKER = """
#!/bin/bash
SOCK="${TF_API#unix:}"
api() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $TF_TOKEN" -d "$2" "http://tf/v1/$1"; }
ID=$(api next '{}' | grep -o '"id": *"[A-Za-z0-9_.-]*-[0-9]*"' | head -1 | grep -o '[A-Za-z0-9_.-]*-[0-9]*')
[ -z "$ID" ] && exit 0
api take "{\\"id\\":\\"$ID\\"}" > /dev/null
api done "{\\"id\\":\\"$ID\\",\\"result\\":\\"작업 완료\\"}" > /dev/null
"""


class Recursion(unittest.TestCase):
    def setUp(self):
        if not shutil.which("curl"):
            self.skipTest("curl 없음")
        os.environ["PYTHONPATH"] = REPO + os.pathsep + os.environ.get("PYTHONPATH", "")
        self.dir, self.e = project()
        md, mp = module(self.dir, "Leader", ["directive", "decision", "report", "incident"])
        script(md, "run", OUTER_LEADER)
        self.e.register(mp)
        # M3 — 안쪽 층을 품은 daemon 모듈
        md, mp = module(self.dir, "M3", ["job"], command=[PY, "-m", "taskforce.bridge"], mode="daemon")
        imd, _ = module(md, "Leader", ["job", "decision"])
        script(imd, "run", INNER_LEADER)
        wmd, _ = module(md, "Worker", ["task"])
        script(wmd, "run", WORKER)
        with open(os.path.join(md, "inner.toml"), "w") as f:
            f.write('modules = ["modules/Leader/module.toml", "modules/Worker/module.toml"]\nbeat = 0.1\nsync = 0.1\n')
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.05, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        if hasattr(self, "th"):
            self.stop = True
            self.svc._changed()
            self.th.join(5)

    def wait(self, cond, secs=40):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.1)
        return False

    def test_escalation_and_result_cross_layers(self):
        d = self.e.send("@outer", "/Leader", "directive", {"text": "시장 조사"})
        ok = self.wait(lambda: self.e.queue("@outer"))
        if not ok:
            for r in self.e.store.db.execute("SELECT id, from_addr, to_addr, kind, status, result FROM tickets"):
                print(dict(r))
            err = os.path.join(self.e.dir, "runs")
            for f in sorted(os.listdir(err)):
                if f.endswith(".err") and os.path.getsize(os.path.join(err, f)):
                    print(f, open(os.path.join(err, f)).read()[-800:])
        self.assertTrue(ok, "사람에게 보고가 오지 않았어요")
        rep = self.e.get("@outer", self.e.queue("@outer")[0]["id"])
        self.assertIn("작업 완료", rep["data"]["summary"])
        trace = self.e.store.ticket(d)["trace"]
        self.assertEqual(rep["trace"], trace)
        # 바깥에서 본 안쪽의 결정 요청: M3가 바깥 Leader에게 보낸 decision, 승인됨 — 제목·본문이 층을 넘어 그대로(issue #105)
        dec = self.e.store.db.execute("SELECT * FROM tickets WHERE kind='decision'").fetchone()
        self.assertEqual((dec["from_addr"], dec["to_addr"], dec["status"]), ("/M3", "/Leader", "done"))
        self.assertEqual((dec["title"], dec["body"]), ("안쪽 일을 진행할까?", "**진행할까?** 위임 범위 밖이에요."))
        self.assertEqual(dec["trace"], trace)
        # 안쪽 층은 독립 티켓 프로젝트 — 따로 ID를 세고, 같은 trace를 잇는다
        from taskforce.core import Engine
        inner = Engine(os.path.join(self.e.home("M3"), "inner"))
        rows = inner.store.db.execute("SELECT kind, status, trace FROM tickets "  # 시작 때 형식 알림(issue #206)은 빼고
                                      "WHERE json_extract(data, '$.kind') IS NOT 'schema_missing' ORDER BY id").fetchall()
        self.assertEqual([r["kind"] for r in rows], ["job", "decision", "task"])
        self.assertTrue(all(r["status"] == "done" for r in rows))
        self.assertTrue(all(r["trace"] == trace for r in rows))


if __name__ == "__main__":
    unittest.main()
