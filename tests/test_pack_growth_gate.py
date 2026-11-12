"""코어 팩 AR의 성장 점검 사전 확인(issue #397) — 지난 점검 뒤 층에 처리된 일이 없을 때만 0, 그 밖은 AR에게."""
import json
import os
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


if __name__ == "__main__":
    unittest.main()
