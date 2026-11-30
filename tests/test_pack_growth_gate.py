"""코어 팩 AR의 성장 점검 사전 확인(issue #397) — 지난 점검 뒤 층에 처리된 일이 없을 때만 0, 그 밖은 AR에게."""
import json
import os
import subprocess
import sys
import tomllib
import unittest

from taskforce.core import Engine

from test_pack_timer_gates import Base, gate_cmd

PREV = "2026-11-02T10:00:00+09:00"
AFTER = "2026-11-05T12:00:00+09:00"
AT = "2026-11-09T10:00:00+09:00"


def pack_toml(module, name):
    with open(os.path.join(Engine.PACKS_DIR, module, name), "rb") as f:
        return tomllib.load(f)


class GrowthGate(Base):
    def created(self, *extra):
        return [{"from": "@timer", "to": "/AR", "kind": "growth-check", "ticket": "AR-5", "at": PREV},
                {"from": "@timer", "to": "/AR", "kind": "growth-check", "ticket": "AR-9", "at": AT}, *extra]

    def gate(self, **kw):
        t = {"id": "AR-9", "from_addr": "@timer", "kind": "growth-check", "data": {"scheduled_at": AT}, **kw}
        return self.run_gate("AR", t, "/AR")

    def test_pack_contract(self):
        self.assertIn("growth-check", {t["name"] for t in pack_toml("AR", "module.toml")["timers"]})
        self.assertIn("growth-gate.py", gate_cmd("AR", "growth-check")[-1])
        self.assertNotIn("growth-check", {a["kind"] for a in pack_toml("AR", "module.toml")["accepts"]})
        self.assertNotIn("growth-check", {t["name"] for t in pack_toml("Leader", "module.toml")["timers"]})
        self.assertNotIn("growth-check", pack_toml("Leader", "agent.toml")["gates"])
        self.assertFalse(os.path.exists(os.path.join(Engine.PACKS_DIR, "Leader", "tools", "growth-gate.py")))

    def test_quiet_since_last_exits_0(self):
        self.events = {"ticket.created": self.created(),
                       "run.ended": [{"run": 1, "module": "AR", "exit_code": 0, "at": AFTER}]}  # 지난 점검 자신의 실행
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        self.assertIn(PREV, g.stdout)

    def test_work_or_doubt_wakes_ar(self):
        for name, events in [
                ("티켓 1건", {"ticket.created": self.created({"from": "/Leader", "to": "/DV", "ticket": "DV-7", "at": AFTER})}),
                ("남의 정기 일정도 일", {"ticket.created": self.created({"from": "@timer", "to": "/AU", "ticket": "AU-3", "at": AFTER})}),
                ("끝난 실행 1건", {"ticket.created": self.created(),
                                  "run.ended": [{"run": 2, "module": "DV", "exit_code": 0, "at": AFTER}]}),
                ("지난 점검 없음", {"ticket.created": self.created()[1:]}),
                ("입력 빔", {}),
                ("상한에 닿음", {"ticket.created": self.created(*[{"from": "/DV", "ticket": f"DV-{i}", "at": AFTER}
                                                              for i in range(10000)])})]:
            with self.subTest(name):
                self.events = events
                self.assertNotEqual(self.gate().returncode, 0, name)
        self.events = {"ticket.created": self.created()}
        self.assertNotEqual(self.gate(from_addr="/Leader").returncode, 0)

    def test_playbook_and_charter(self):
        with open(os.path.join(Engine.PACKS_DIR, "AR", "MODULE.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("tools/growth-gate.py", text)
        self.assertIn("tf observe", text)
        with open(os.path.join(Engine.PACKS_DIR, "AR", "CHARTER.md"), encoding="utf-8") as f:
            self.assertIn("AR이 매주 스스로 하는 층 흐름 점검", f.read())
        for name in ("CHARTER.md", "MODULE.md"):
            with open(os.path.join(Engine.PACKS_DIR, "Leader", name), encoding="utf-8") as f:
                self.assertNotIn("growth-check", f.read())
        self.assertIn("python3 tools/growth-summary.py", text)  # issue #485


class GrowthSummary(Base):
    """지표 요약 스크립트(issue #485) — tf observe 두 번을 파일로 두고 판단할 칸만 짧게 찍는다."""

    def test_summary(self):
        g = lambda to, kind, n, cost, p50=0, open_=0: {"to": to, "kind": kind, "received": n, "open": open_,
                                                     "wait_min": {"p50": p50}, "usage": {"runs": n, "cost_usd": cost}}
        self.events = {
            "usage": {"since": PREV, "until": AT, "total": 9,
                      "groups": [g("/DV", "engine-fix", 3, 2.5, p50=4), g("/EW", "watch", 5, 0.1), g("/DV", "ops", 1, 0.333)]},
            "run.": [{"type": "run.ended", "module": "DV", "exit_code": 1, "failure": "usage_limit"},
                     {"type": "run.ended", "module": "DV", "exit_code": 0},
                     {"type": "run.permission_denied", "module": "AR"}]}
        with open(os.path.join(self.home, "events.json"), "w") as f:
            json.dump(self.events, f)
        self.run_gate("AR", {"kind": "growth-check", "data": {}}, "/AR")  # 가짜 tf를 만든다
        env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        p = subprocess.run([sys.executable, os.path.join(Engine.PACKS_DIR, "AR", "tools", "growth-summary.py"), PREV, "out"],
                           cwd=self.home, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        s = json.loads(p.stdout)
        self.assertEqual(s["cost_by_module"], {"/DV": 2.83, "/EW": 0.1})
        self.assertEqual(s["top_cost"][0]["kind"], "engine-fix")
        self.assertEqual([w["kind"] for w in s["waiting"]], ["engine-fix"])
        self.assertEqual(s["busiest"][0]["to"], "/EW")
        self.assertEqual(s["failures"], {"DV:usage_limit": 1})
        self.assertEqual(s["permission_denied"], {"AR": 1})
        for name in ("stats.json", "runs.json"):
            self.assertTrue(os.path.exists(os.path.join(self.home, "out", name)))


if __name__ == "__main__":
    unittest.main()
