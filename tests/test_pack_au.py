"""코어 팩 AU의 정기 감사 사전 확인(issue #223) — 새 근거가 없을 때만 0, 그 밖은 claude에게 넘긴다."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

from taskforce.core import Engine
from taskforce.sdk.agent_module import gate_command

from helpers import playbook

AU = os.path.join(Engine.PACKS_DIR, "AU")
LAST = "2026-10-31T00:00:00+00:00"
AFTER = "2026-10-31T09:00:01+0900"  # LAST 1초 뒤(시간대 다름)
TIMER = {"id": "AU-9", "from_addr": "@timer", "kind": "audit", "data": {"scheduled_at": "2026-10-31T12:00:00+00:00"}}


class PackAUGate(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        os.makedirs(os.path.join(self.home, "notes", "audits"))
        with open(os.path.join(self.home, "notes", "audits", "2026-10-31-AU-8-periodic.md"), "w") as f:
            f.write(f'# 정기 감사 AU-8\n\n감사 시각(다음 감사의 "지난 감사 시각"): {LAST}\n')
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        self.events = {}
        self.dir = [{"address": "/DV", "accepts": {"engine-fix": {}, "ops": {}}}, {"address": "/LN", "accepts": {"ops": {}}}]
        self.tickets = {}

    def gate(self, ticket=TIMER):
        with open(os.path.join(self.home, "events.json"), "w") as f:
            json.dump({"observe": self.events, "dir": self.dir, "show": self.tickets}, f)
        with open(os.path.join(self.bin, "tf"), "w") as f:  # 가짜 tf — observe는 --type별 사건과 --since 기록, dir·show는 준비한 값
            f.write(f"#!{sys.executable}\nimport json, sys\na = sys.argv\nd = json.load(open('events.json'))\n"
                    f"if a[1] == 'dir': print(json.dumps(d['dir'])); sys.exit()\n"
                    f"if a[1] == 'show': print(json.dumps(d['show'][a[2]])); sys.exit()\n"
                    f"open('since.txt', 'w').write(a[a.index('--since') + 1])\n"
                    f"print(json.dumps(d['observe'].get(a[a.index('--type') + 1], [])))\n")
        os.chmod(os.path.join(self.bin, "tf"), 0o755)
        with open(os.path.join(AU, "agent.toml"), "rb") as f:
            cmd = gate_command(tomllib.load(f)["gates"]["audit"])  # 홈에 tools/ 없이 팩 것을 바로 쓴다(issue #263)
        env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "TF_ADDR": "/AU"}
        return subprocess.run(cmd, cwd=self.home, input=json.dumps(ticket), capture_output=True, text=True, env=env)

    def test_no_evidence_records_and_exits_0(self):
        self.events = {"ticket.created": [{"from": "@timer", "ticket": f"EW-{i}", "at": AFTER} for i in range(1000)]  # 타이머 티켓만 쌓임(issue #411)
                                         + [{"from": "/AU", "ticket": "LN-1", "at": AFTER}],
                       "module.": [{"type": "module.rules_changed", "at": LAST},  # 지난 감사가 본 경계 사건(issue #251)
                                   {"type": "module.backoff", "at": AFTER},  # 소음(issue #340)
                                   {"type": "module.backoff_ended", "at": AFTER}],
                       "run.ended": [{"run": 1, "exit_code": 0, "at": AFTER},
                                     {"run": 2, "exit_code": 75, "at": AFTER}]}  # 일시 실패 — 엔진이 다시 시도
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        with open(os.path.join(self.home, "since.txt")) as f:
            self.assertEqual(f.read(), LAST)
        with open(os.path.join(self.home, "notes", "audits", "2026-10-31-AU-9-periodic.md")) as f:  # 다음 감사의 시작점
            self.assertIn('감사 시각(다음 감사의 "지난 감사 시각"): 2026-10-31T12:00:00+00:00', f.read())

    def test_backlogged_timer_exits_0_without_record(self):
        self.events = {"ticket.created": [{"from": "/Leader", "ticket": "AU-7", "at": AFTER}]}  # 근거가 있어도
        old = {**TIMER, "data": {"scheduled_at": "2026-10-31T09:00:00+0900"}}  # LAST와 같은 시각(시간대 다름) — 밀린 티켓
        g = self.gate(old)
        self.assertEqual(g.returncode, 0, g.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "since.txt")))  # observe를 부르지 않는다
        self.assertEqual(os.listdir(os.path.join(self.home, "notes", "audits")), ["2026-10-31-AU-8-periodic.md"])

    def test_evidence_or_doubt_goes_to_claude(self):
        for events in ({"ticket.created": [{"from": "/Leader", "ticket": "AU-7", "at": AFTER}]},
                       {"module.": [{"type": "module.rules_changed", "at": AFTER}]},
                       {"run.ended": [{"run": 2, "exit_code": 1, "at": AFTER}]},
                       {"run.ended": [{"run": i, "exit_code": 0, "at": AFTER} for i in range(100000)]}):  # 상한에 닿음
            self.events = events
            g = self.gate()
            self.assertNotEqual(g.returncode, 0, events)
            self.assertFalse(os.path.exists(os.path.join(self.home, "notes", "audits", "2026-10-31-AU-9-periodic.md")))
        self.events = {}
        self.assertNotEqual(self.gate({**TIMER, "from_addr": "/Leader"}).returncode, 0)
        shutil.rmtree(os.path.join(self.home, "notes"))  # 지난 감사 기록이 없으면 첫 감사 — claude가 7일 전부터
        self.assertNotEqual(self.gate().returncode, 0)

    def test_timer_report_up_is_not_evidence(self):
        """정기 일정이 낳은 @up 보고는 근거가 아니다 — 사람 지시·incident에서 온 보고는 센다(tf issue #512)."""
        rep = lambda tid, root: {"from": "/Leader", "to": "@up", "kind": "report", "ticket": tid,
                                 "trace": f"/:{root}", "at": AFTER}
        self.tickets = {"LEADER-1": {"id": "LEADER-1", "from_addr": "@timer"},
                        "LEADER-2": {"id": "LEADER-2", "from_addr": "@outer"}}
        self.events = {"ticket.created": [rep("LEADER-9", "LEADER-1")]}
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        os.remove(os.path.join(self.home, "notes", "audits", "2026-10-31-AU-9-periodic.md"))
        for other in (rep("LEADER-8", "LEADER-2"),  # 사람 지시에서 시작된 보고
                      rep("LEADER-7", "OUT-1"),  # 뿌리를 못 찾음(바깥 층 trace)
                      {**rep("LEADER-6", "LEADER-1"), "kind": "decision"}):  # 정기 일정이어도 decision은 센다
            self.events = {"ticket.created": [rep("LEADER-9", "LEADER-1"), other]}
            g = self.gate()
            self.assertEqual(g.returncode, 1, (other, g.stdout))
            self.assertIn(other["ticket"], g.stdout)

    def test_no_red_test_done_goes_to_claude(self):
        """engine-fix를 `no-red-test:` 줄로 끝낸 티켓은 근거다 — 쓰는 쪽(DV)과 허락하는 쪽이 같아 AU가 센다(tf issue #494)."""
        done = lambda tid, by: {"ticket": tid, "from": "doing", "to": "done", "by": by, "at": AFTER}
        self.events = {"ticket.transition": [done("DV-1", "/DV"), done("DV-2", "/DV"), done("LN-3", "/LN"),
                                             {**done("DV-0", "/DV"), "at": LAST},  # 지난 감사가 본 경계
                                             {"ticket": "DV-4", "from": "todo", "to": "doing", "by": "/DV", "at": AFTER}]}
        self.tickets = {"DV-1": {"id": "DV-1", "kind": "engine-fix", "result": "고쳤다\n## 확인\n- `no-red-test: 리팩터라 동작이 같다`"},
                        "DV-2": {"id": "DV-2", "kind": "engine-fix", "result": "고쳤다\n## 확인\n- red: test_x 실패"},
                        "LN-3": {"id": "LN-3", "kind": "ops", "result": "no-red-test: 상관없음"}}
        g = self.gate()
        self.assertEqual(g.returncode, 1, g.stdout)
        self.assertIn(f"no-red-test 점검(since {LAST}): 1건 ['DV-1']", g.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.home, "notes", "audits", "2026-10-31-AU-9-periodic.md")))
        self.tickets["DV-1"]["result"] = "고쳤다 — 되돌림 확인(no-red-test 관문)은 red"  # 줄이 아니면 세지 않는다
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)

    def test_module_md_describes_gate(self):
        text = playbook("AU")
        for s in ("tools/audit-gate.py", "gate.output", '감사 시각(다음 감사의 "지난 감사 시각"): '):
            self.assertIn(s, text)


if __name__ == "__main__":
    unittest.main()
