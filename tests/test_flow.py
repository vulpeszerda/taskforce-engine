"""전체 흐름 — 엔진 프로세스 + 실제 모듈 프로세스(구현 완료 기준 ① mock 흐름 · claude 아닌 모듈).

사람 → Leader(directive) → Leader가 ST에 recall을 던지고 블로커로 걸고 내려놓음 →
ST(bash + curl, 파이썬·LLM 아님)가 처리 → Leader가 다시 깨어나 결과를 읽고 사람에게 report(@up) → 사람이 확인.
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

LEADER = f"""
#!{sys.executable}
import sys; sys.path.insert(0, {REPO!r})
from taskforce.client import Client
c = Client()
t = c.call("next")
if not t:
    sys.exit(0)
c.call("take", id=t["id"])
if t["kind"] == "directive":
    resolved = [l for l in t["log"] if l["type"] == "blocker_resolved"]
    if not resolved:
        c.call("send", to="/ST", kind="recall", title="자료 조회", body="지시를 처리하려고 자료를 찾아요.",
               data={{"query": t["data"]["text"]}}, blocks=t["id"])
    else:
        r = resolved[0]["data"]["result"]
        c.call("send", to="@up", kind="report", body={{"summary": "조회 결과: " + r}})
        c.call("done", id=t["id"], result="보고함")
elif t["kind"] == "incident":
    c.call("done", id=t["id"], result="확인")
print('{{"handled":["%s"],"note":"leader"}}' % t["id"])
"""

ST = """
#!/bin/bash
# 파이썬도 LLM도 아닌 모듈 — bash + curl로 같은 티켓 API를 부른다.
SOCK="${TF_API#unix:}"
api() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $TF_TOKEN" -d "$2" "http://tf/v1/$1"; }
ID=$(api next '{}' | grep -o '"id": *"[A-Za-z0-9_.-]*-[0-9]*"' | head -1 | grep -o '[A-Za-z0-9_.-]*-[0-9]*')
[ -z "$ID" ] && exit 0
api take "{\\"id\\":\\"$ID\\"}" > /dev/null
api done "{\\"id\\":\\"$ID\\",\\"result\\":\\"팩: 3건\\"}" > /dev/null
echo '{"handled":["'$ID'"],"note":"bash"}'
"""

BROKEN = """
#!/bin/bash
# 티켓을 잡고 죽는다 → 티켓 규칙(2회 실패면 dropped + incident)
SOCK="${TF_API#unix:}"
api() { curl -s --unix-socket "$SOCK" -H "Authorization: Bearer $TF_TOKEN" -d "$2" "http://tf/v1/$1"; }
ID=$(api next '{}' | grep -o '"id": *"[A-Za-z0-9_.-]*-[0-9]*"' | head -1 | grep -o '[A-Za-z0-9_.-]*-[0-9]*')
[ -n "$ID" ] && api take "{\\"id\\":\\"$ID\\"}" > /dev/null
exit 3
"""

CRASH = """
#!/bin/bash
exit 7
"""


class Flow(unittest.TestCase):
    def setUp(self):
        if not shutil.which("curl"):
            self.skipTest("curl 없음")
        self.dir, self.e = project()
        md, mp = module(self.dir, "Leader", ["directive", "decision", "report", "incident"], command=["./run"])
        script(md, "run", LEADER)
        self.e.register(mp)
        md, mp = module(self.dir, "ST", ["record", "recall"], command=["./run"])
        script(md, "run", ST)
        self.e.register(mp)
        md, mp = module(self.dir, "Broken", ["ops", "incident"], command=["./run"])
        script(md, "run", BROKEN)
        self.e.register(mp)
        md, mp = module(self.dir, "Crash", ["ops"], command=["./run"])
        script(md, "run", CRASH)
        self.e.register(mp)
        self.svc = Service(self.e)
        self.stop = False
        self.th = threading.Thread(target=self.svc.serve, kwargs={"beat": 0.05, "until": lambda: self.stop}, daemon=True)
        self.th.start()

    def tearDown(self):
        if hasattr(self, "th"):
            self.stop = True
            self.svc._wake.set()
            self.th.join(5)

    def wait(self, cond, secs=15):
        end = time.time() + secs
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.05)
        return False

    def test_directive_to_report(self):
        d = self.e.send("@outer", "/Leader", "directive", {"text": "시장 조사"})
        self.assertTrue(self.wait(lambda: self.e.queue("@outer")), "사람에게 보고가 오지 않았어요")
        rep = self.e.queue("@outer")[0]
        full = self.e.get("@outer", rep["id"])
        self.assertEqual(full["kind"], "report")
        self.assertIn("팩: 3건", full["data"]["summary"])
        self.assertTrue(full["title"].startswith("조회 결과"))  # 옛 형식(data만)은 엔진이 제목을 채운다
        self.assertEqual(full["trace"], self.e.store.ticket(d)["trace"])  # trace가 끝까지 이어짐
        self.assertTrue(self.wait(lambda: self.e.store.ticket(d)["status"] == "done"))
        self.e.done("@outer", rep["id"], "확인")
        runs = self.e.store.db.execute("SELECT module, status FROM runs").fetchall()
        self.assertTrue(any(r["module"] == "ST" and r["status"] == "ok" for r in runs))

    def test_two_failures_drop_and_incident(self):
        t = self.e.send("/Leader", "/Broken", "ops", {"action": "x"}, _trusted=True)
        self.assertTrue(self.wait(lambda: self.e.store.ticket(t)["status"] == "dropped"))
        self.assertEqual(self.e.store.ticket(t)["fail_count"], 2)
        inc = self.e.store.db.execute("SELECT * FROM tickets WHERE kind='incident'").fetchall()
        self.assertTrue(inc)
        self.assertTrue(self.wait(lambda: self.e.store.ticket(inc[0]["id"])["status"] == "done"))

    def test_dropped_incident_sends_no_new_incident(self):
        # incident 처리에 실패해도 새 incident를 보내지 않는다 — 연쇄 방지(issue #81)
        t = self.e.engine_send("@engine", "/Broken", "incident", "X 이상", "r", {"module": "X", "reason": "r"})
        self.assertTrue(self.wait(lambda: self.e.store.ticket(t)["status"] == "dropped"))
        time.sleep(0.3)
        inc = self.e.store.db.execute("SELECT id FROM tickets WHERE kind='incident' "  # 시작 때 형식 알림(issue #206)은 빼고
                                      "AND json_extract(data, '$.kind') IS NOT 'schema_missing'").fetchall()
        self.assertEqual([r["id"] for r in inc], [t])

    def test_crash_before_take_pauses_module(self):
        t = self.e.send("/Leader", "/Crash", "ops", {"action": "x"}, _trusted=True)
        self.assertTrue(self.wait(lambda: self.e.store.meta_get("paused:Crash", False)))
        self.assertEqual(self.e.store.ticket(t)["status"], "todo")  # 티켓은 그대로 — 판단은 Leader가
        n = self.e.store.db.execute("SELECT COUNT(*) FROM runs WHERE module='Crash'").fetchone()[0]
        time.sleep(0.5)
        self.assertEqual(self.e.store.db.execute("SELECT COUNT(*) FROM runs WHERE module='Crash'").fetchone()[0], n)
        self.assertTrue(self.e.store.db.execute("SELECT 1 FROM tickets WHERE kind='incident'").fetchone())


if __name__ == "__main__":
    unittest.main()
