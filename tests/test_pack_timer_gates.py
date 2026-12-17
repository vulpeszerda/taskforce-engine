"""코어 팩 Leader·LN의 정기 일정 사전 확인(issue #310) — 할 일 없을 때만 0, 그 밖은 claude에게 넘긴다."""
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

PREV = "2026-11-08T09:00:00+09:00"
AFTER = "2026-11-08T12:00:00+09:00"
AT = "2026-11-09T09:00:00+09:00"


def gate_cmd(module, kind):
    with open(os.path.join(Engine.PACKS_DIR, module, "agent.toml"), "rb") as f:
        return gate_command(tomllib.load(f)["gates"][kind])


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        self.events = {}

    def run_gate(self, module, ticket, addr):
        with open(os.path.join(self.home, "events.json"), "w") as f:
            json.dump(self.events, f)
        with open(os.path.join(self.bin, "tf"), "w") as f:  # 가짜 tf observe — --type별 사건, --usage면 "usage", 인자 기록
            f.write(f"#!{sys.executable}\nimport json, sys\na = sys.argv\nev = json.load(open('events.json'))\n"
                    f"open('args.txt', 'a').write(' '.join(a[1:]) + '\\n')\n"
                    f"print(json.dumps(ev.get('usage', {{}}) if '--usage' in a else ev.get(a[a.index('--type') + 1], [])))\n")
        os.chmod(os.path.join(self.bin, "tf"), 0o755)
        env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "TF_ADDR": addr}
        return subprocess.run(gate_cmd(module, ticket["kind"]), cwd=self.home, input=json.dumps(ticket),
                              capture_output=True, text=True, env=env)


class LeaderTimerGate(Base):
    def ticket(self, kind="daily-report", **kw):
        return {"id": "LEADER-9", "from_addr": "@timer", "kind": kind, "data": {"scheduled_at": AT}, **kw}

    def created(self, *extra, kind="daily-report"):
        return [{"from": "@timer", "to": "/Leader", "kind": kind, "ticket": "LEADER-5", "at": PREV},
                {"from": "@timer", "to": "/Leader", "kind": kind, "ticket": "LEADER-9", "at": AT}, *extra]

    def gate(self, ticket):
        return self.run_gate("Leader", ticket, "/Leader")

    def test_gates_cover_all_timers(self):
        with open(os.path.join(Engine.PACKS_DIR, "Leader", "module.toml"), "rb") as f:
            timers = {t["name"] for t in tomllib.load(f)["timers"]}
        self.assertEqual(timers, {"sweep", "daily-report", "usage-report"})  # growth-check는 AR(issue #397)
        for kind in timers:
            self.assertIn("timer-gate.py", gate_cmd("Leader", kind)[-1])

    def test_quiet_since_last_exits_0(self):
        for kind in ("sweep", "daily-report"):
            self.events = {"ticket.created": self.created(  # 남의 정기 일정·내 보고는 근거가 아니다
                {"from": "@timer", "to": "/AU", "kind": "audit", "ticket": "AU-3", "at": AFTER},
                {"from": "/Leader", "to": "@up", "kind": "report", "ticket": "LEADER-6", "at": AFTER}, kind=kind),
                "module.": [{"type": "module.rules_changed", "at": PREV},  # 지난 일정과 같은 시각 — 이미 본 것
                            {"type": "module.backoff", "at": AFTER},  # 한도로 쉰 기록은 새 일이 아니다(issue #481)
                            {"type": "module.backoff_ended", "at": AFTER}],
                "run.ended": [{"run": 1, "exit_code": 0, "at": AFTER}, {"run": 3, "exit_code": 75, "at": AFTER}]}
            g = self.gate(self.ticket(kind))
            self.assertEqual(g.returncode, 0, g.stdout)
            self.assertIn(PREV, g.stdout)

    def test_activity_or_doubt_goes_to_claude(self):
        for events in ({"ticket.created": self.created({"from": "/DV", "to": "/Leader", "ticket": "DV-1", "at": AFTER})},
                       {"ticket.created": self.created(), "module.": [{"type": "module.charter_updated", "at": AFTER}]},
                       {"ticket.created": self.created(), "run.ended": [{"run": 2, "exit_code": 1, "at": AFTER}]},
                       {"ticket.created": self.created()[1:]},  # 지난 같은 일정이 없음 — 첫 실행
                       {"ticket.created": [{"from": "/DV", "ticket": f"DV-{i}", "at": AFTER} for i in range(10000)]}):
            self.events = events
            self.assertNotEqual(self.gate(self.ticket()).returncode, 0, events)
        self.events = {"ticket.created": self.created()}
        self.assertNotEqual(self.gate(self.ticket(from_addr="/AU")).returncode, 0)

    def test_usage_report_skips_only_without_other_usage(self):
        own = {"ticket": "LEADER-4", "kind": "usage-report", "turns": 12, "cost_usd": 0.3}
        self.events = {"usage": {"tickets": [own, {"ticket": "AU-3", "kind": "audit", "turns": 0, "cost_usd": 0}]}}
        g = self.gate(self.ticket("usage-report"))
        self.assertEqual(g.returncode, 0, g.stdout)
        with open(os.path.join(self.home, "args.txt")) as f:  # 전날 지역 자정~자정
            self.assertIn("--since 2026-11-08T00:00:00+09:00 --until 2026-11-09T00:00:00+09:00", f.read())
        self.events = {"usage": {"tickets": [own, {"ticket": "DV-1", "kind": "engine-fix", "turns": 40, "cost_usd": 1.2}]}}
        self.assertNotEqual(self.gate(self.ticket("usage-report")).returncode, 0)

    def test_playbook_and_charter_name_usage_report(self):
        self.assertIn("tools/timer-gate.py", playbook("Leader"))
        with open(os.path.join(Engine.PACKS_DIR, "Leader", "CHARTER.md"), encoding="utf-8") as f:
            self.assertIn("usage-report", f.read())


class LNLearnGate(Base):
    def gate(self, tid="LN-9", **kw):
        return self.run_gate("LN", {"id": tid, "from_addr": "@timer", "kind": "learn", **kw}, "/LN")

    def write(self, name, text):
        os.makedirs(os.path.join(self.home, "notes"), exist_ok=True)
        with open(os.path.join(self.home, "notes", name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_unchanged_ledger_exits_0(self):
        self.write("signals.md", "- 신호 1\n")
        self.assertNotEqual(self.gate("LN-1").returncode, 0)  # 첫 learn — claude
        self.assertNotEqual(self.gate("LN-1").returncode, 0)  # 같은 티켓 재시도 — 다시 claude
        g = self.gate("LN-2")
        self.assertEqual(g.returncode, 0, g.stdout)  # 장부 그대로 — claude 없이
        self.write("on-hold.md", "- 보류 1\n")
        self.assertNotEqual(self.gate("LN-3").returncode, 0)  # 보류함이 바뀜
        self.assertEqual(self.gate("LN-4").returncode, 0)
        self.assertNotEqual(self.gate("LN-5", from_addr="/Leader").returncode, 0)

    def test_overdue_effect_goes_to_claude(self):  # issue #344 — 장부가 그대로여도 다시 볼 날이 지났으면
        self.write("effects.md", "- LN-3 · /DV · 재지적 수: 4→0 · 단계: 플레이북 · 다시 볼 날: 2026-11-09 · 상태: 재는 중\n")
        self.assertNotEqual(self.gate("LN-1").returncode, 0)
        g = self.gate("LN-2", data={"scheduled_at": AT})
        self.assertNotEqual(g.returncode, 0, g.stdout)
        self.assertIn("1개", g.stdout)

    def test_effect_not_due_or_closed_exits_0(self):
        self.write("effects.md", "- LN-3 · /DV · 재지적 수: 4→0 · 단계: 플레이북 · 다시 볼 날: 2026-11-10 · 상태: 재는 중\n"
                                 "- LN-4 · /AU · 중복 지시: 2→0 · 단계: 규칙 · 다시 볼 날: 2026-11-01 · 상태: 효과 있음\n")
        self.assertNotEqual(self.gate("LN-1").returncode, 0)
        g = self.gate("LN-2", data={"scheduled_at": AT})
        self.assertEqual(g.returncode, 0, g.stdout)

    def test_resync_after_learn_edits_ledger(self):  # issue #526 — learn이 장부를 고쳐도 다음 learn이 헛돌지 않게
        self.write("signals.md", "- 신호 1\n")
        self.assertNotEqual(self.gate("LN-1").returncode, 0)
        self.write("effects.md", "- LN-1이 잰 결과\n")  # learn 실행 중 장부 수정
        # 홈 래퍼로 부른다 — 팩 절대 경로 직접 호출은 무인 실행에서 막힌다(issue #528)
        os.makedirs(os.path.join(self.home, "tools"))
        shutil.copy(os.path.join(Engine.PACKS_DIR, "LN", "tools", "gate-resync.py"), os.path.join(self.home, "tools"))
        learn_gate = gate_cmd("LN", "learn")[-1]
        r = subprocess.run([sys.executable, "tools/gate-resync.py", learn_gate, "LN-1"], cwd=self.home,
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        g = self.gate("LN-2")
        self.assertEqual(g.returncode, 0, g.stdout)  # 새 신호 없음 — claude 없이
        self.write("signals.md", "- 신호 1\n- 신호 2\n")
        self.assertNotEqual(self.gate("LN-3").returncode, 0)  # 새 신호 — claude

    def test_playbook_describes_gate(self):
        self.assertIn("python3 tools/gate-resync.py <팩 learn-gate.py> <티켓ID>", playbook("LN"))
        self.assertNotIn("tools/learn-gate.py --resync", playbook("LN"))
        self.assertIn("notes/effects.md", playbook("LN"))


if __name__ == "__main__":
    unittest.main()
