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

    def gate(self, ticket=TIMER):
        with open(os.path.join(self.home, "events.json"), "w") as f:
            json.dump(self.events, f)
        with open(os.path.join(self.bin, "tf"), "w") as f:  # 가짜 tf observe — --type별 사건, --since를 기록
            f.write(f"#!{sys.executable}\nimport json, sys\na = sys.argv\n"
                    f"open('since.txt', 'w').write(a[a.index('--since') + 1])\n"
                    f"print(json.dumps(json.load(open('events.json')).get(a[a.index('--type') + 1], [])))\n")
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

    def test_module_md_describes_gate(self):
        text = playbook("AU")
        for s in ("tools/audit-gate.py", "gate.output", '감사 시각(다음 감사의 "지난 감사 시각"): '):
            self.assertIn(s, text)


if __name__ == "__main__":
    unittest.main()
