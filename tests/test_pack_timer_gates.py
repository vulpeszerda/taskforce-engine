"""코어 팩 Leader·LN의 정기 일정 사전 확인(issue #310) — 할 일 없을 때만 0, 그 밖은 claude에게 넘긴다."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime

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
                    f"print(json.dumps(ev['show'][a[2]] if a[1] == 'show' else ev.get('usage', {{}}) if '--usage' in a\n"
                    f"                 else ev.get(a[a.index('--type') + 1], [])))\n")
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
        self.events = {"ticket.created": self.created(  # 남의 정기 일정·내 보고는 근거가 아니다
            {"from": "@timer", "to": "/AU", "kind": "audit", "ticket": "AU-3", "at": AFTER},
            {"from": "/Leader", "to": "@up", "kind": "report", "ticket": "LEADER-6", "at": AFTER}),
            "module.": [{"type": "module.rules_changed", "at": PREV},  # 지난 일정과 같은 시각 — 이미 본 것
                        {"type": "module.backoff", "at": AFTER},  # 한도로 쉰 기록은 새 일이 아니다(issue #481)
                        {"type": "module.backoff_ended", "at": AFTER}],
            "run.ended": [{"run": 1, "exit_code": 0, "at": AFTER}, {"run": 3, "exit_code": 75, "at": AFTER}]}
        g = self.gate(self.ticket())
        self.assertEqual(g.returncode, 0, g.stdout)
        self.assertIn(PREV, g.stdout)

    def sweep(self, tickets, prev=PREV, at=AT, prev_status="done", **events):
        """tickets = {id: (받는 곳, 상태, 상태가 바뀐 시각, 블로커…)} — 만든 때는 모두 한 달 전. 블로커는 ID(안 풀림)나 dict.
        prev·at = 지난·이번 sweep의 예정 시각(기본값은 일요일→월요일이라 주가 바뀐다). 지난 sweep은 예정보다 10초 늦게 만들어졌다."""
        old = "2026-10-08T09:00:00+09:00"
        self.events = {
            "ticket.created": [*({"from": "/AU", "to": v[0], "kind": "k", "ticket": k, "at": old} for k, v in tickets.items()),
                               {"from": "@timer", "to": "/Leader", "kind": "sweep", "ticket": "LEADER-5",
                                "at": prev.replace(":00+", ":10+")},
                               {"from": "@timer", "to": "/Leader", "kind": "sweep", "ticket": "LEADER-9", "at": at}],
            "ticket.transition": [{"ticket": "LEADER-5", "from": "doing", "to": prev_status, "at": prev},
                                  *({"ticket": k, "from": "doing", "to": v[1], "at": v[2], "run": f"R-{k}"}
                                    for k, v in tickets.items())],
            "show": {"LEADER-5": {"id": "LEADER-5", "status": prev_status, "data": {"scheduled_at": prev}},
                     **{k: {"id": k, "to_addr": v[0], "kind": "k", "title": f"제목 {k}", "status": v[1],
                            "blockers": [b if isinstance(b, dict) else {"blocker_id": b, "resolved_at": None}
                                         for b in v[3:]]} for k, v in tickets.items()}},
            **events}
        return self.gate(self.ticket("sweep", data={"scheduled_at": at}))

    def test_sweep_quiet_when_no_open_ticket_needs_care(self):
        closed = {"DV-1": ("/DV", "done", AFTER)}
        g = self.sweep(closed, **{  # 끝난 티켓의 건너뜀·실패·바뀐 전제, 새 티켓·module.* 사건은 근거가 아니다(issue #551)
            "timer.skipped": [{"module": "DV", "name": "k", "ticket": "DV-1", "at": AFTER}],
            "run.ended": [{"run": "R-DV-1", "exit_code": 1, "at": AFTER}],
            "ticket.changed": [{"ticket": "DV-1", "fields": {"premise_changed": "AU-1"}, "at": AFTER}],
            "module.": [{"type": "module.charter_updated", "at": AFTER}]})
        self.assertEqual(g.returncode, 0, g.stdout)
        fresh = {"DV-2": ("/DV", "todo", AFTER)}
        for events in ({}, {"run.ended": [{"run": "R-DV-2", "exit_code": 75, "at": AFTER}]},
                       {"ticket.changed": [{"ticket": "DV-2", "fields": {"premise_changed": "AU-1"}, "at": PREV},  # 지난번에 본 것
                                           {"ticket": "DV-2", "fields": ["title"], "at": AFTER}]}):
            g = self.sweep(fresh, **events)
            self.assertEqual(g.returncode, 0, (events, g.stdout))

    def test_sweep_wakes_for_each_condition(self):
        fresh = {"DV-2": ("/DV", "todo", AFTER)}
        for name, events in (
                ("건너뛴 일정", {"timer.skipped": [{"module": "DV", "name": "k", "ticket": "DV-2", "at": AFTER}]}),
                ("실패한 실행", {"run.ended": [{"run": "R-DV-2", "exit_code": 1, "at": AFTER}]}),
                ("바뀐 전제", {"ticket.changed": [{"ticket": "DV-2", "fields": {"premise_changed": "AU-1"}, "at": AFTER}]})):
            g = self.sweep(fresh, **events)
            self.assertEqual(g.returncode, 1, (name, g.stdout))
            self.assertIn(name, g.stdout)
            self.assertIn("제목 DV-2", g.stdout)  # 안 끝난 티켓 목록
        g = self.sweep({**fresh, "DV-3": ("/DV", "doing", "2026-10-09T09:00:00+09:00")})  # 8일보다 오래된 것도
        self.assertEqual(g.returncode, 1, g.stdout)
        self.assertIn("멈춘 티켓: DV-3", g.stdout)
        self.assertNotIn("멈춘 티켓: DV-2", g.stdout)
        self.assertIn("제목 DV-2", g.stdout)

    def test_sweep_counts_only_newly_stuck(self):  # issue #561 — 지난 sweep이 이미 본 티켓으로 다시 띄우지 않는다
        mon, tue, wed = (f"2026-11-{d}T09:00:00+09:00" for d in ("09", "10", "11"))
        old = ("/DV", "paused", "2026-11-01T09:00:00+09:00")
        g = self.sweep({"DV-1": old, "DV-2": ("/DV", "todo", old[2], "DV-1")}, prev=tue, at=wed)
        self.assertEqual(g.returncode, 0, g.stdout)
        for moved in ("2026-11-09T12:00:00+09:00",  # 지난 sweep 때는 21시간 — 오래 멈췄다가 상태가 바뀐 티켓도 같다
                      "2026-11-09T09:00:05+09:00"):  # 지난 예정 시각엔 24시간 전, 만든 시각엔 24시간 뒤 — 놓치지 않는다
            g = self.sweep({"DV-1": old, "DV-3": ("/DV", "todo", moved)}, prev=tue, at=wed)
            self.assertEqual(g.returncode, 1, (moved, g.stdout))
            self.assertIn("멈춘 티켓: DV-3", g.stdout)
            self.assertNotIn("멈춘 티켓: DV-1", g.stdout)
            self.assertIn("제목 DV-1", g.stdout)  # 목록에는 그대로 나온다
        for name, kw in (("지난 sweep이 done이 아님", {"prev": tue, "at": wed, "prev_status": "dropped"}),
                         ("주가 바뀜", {"prev": PREV, "at": mon})):
            g = self.sweep({"DV-1": old}, **kw)
            self.assertEqual(g.returncode, 1, (name, g.stdout))
            self.assertIn("멈춘 티켓: DV-1", g.stdout)
        for resolved, want in (("2026-11-10T12:00:00+09:00", 1),  # 지난 sweep 뒤 블로커가 풀렸는데 그대로
                               ("2026-11-09T12:00:00+09:00", 0)):
            blocker = {"blocker_id": "LEADER-1", "resolved_at": datetime.fromisoformat(resolved).timestamp()}
            g = self.sweep({"DV-1": (*old, blocker)}, prev=tue, at=wed)
            self.assertEqual(g.returncode, want, (resolved, g.stdout))

    def test_sweep_ignores_waiting_for_outside(self):
        up = {"LEADER-1": ("@up", "todo", PREV)}
        g = self.sweep({**up, "LEADER-2": ("/Leader", "todo", PREV, "LEADER-1"), "DV-3": ("/DV", "todo", PREV, "LEADER-2")})
        self.assertEqual(g.returncode, 0, g.stdout)
        g = self.sweep({**up, "DV-3": ("/DV", "todo", PREV, "LEADER-1", "AU-4"), "AU-4": ("/AU", "todo", AFTER)})
        self.assertIn("멈춘 티켓: DV-3", g.stdout)  # 안쪽 블로커도 있다
        g = self.sweep({"DV-3": ("/DV", "todo", PREV, "DV-4"), "DV-4": ("@await", "doing", PREV)})
        self.assertIn("멈춘 티켓: DV-4", g.stdout)  # tf await는 바깥이 아니다

    def test_sweep_ignores_skip_while_resting_on_quota(self):
        skip = "2026-11-08T13:00:00+09:00"
        rest = {"type": "module.backoff", "module": "DV", "failure": "quota", "at": AFTER, "until": "2026-11-08T14:00:00+09:00"}
        skipped = [{"module": "DV", "name": "k", "ticket": "DV-2", "at": skip}]
        for want, ticket, rests in (
                (0, ("/DV", "todo", AFTER), [rest]),
                (1, ("/DV", "todo", AFTER), [{**rest, "failure": "auth"}]),
                (1, ("/DV", "todo", AFTER), [{**rest, "module": "AU"}]),
                (1, ("/DV", "todo", AFTER), [rest, {"type": "module.backoff_ended", "module": "DV", "at": skip}]),
                (1, ("/DV", "doing", AFTER), [rest]),
                (1, ("/DV", "todo", AFTER, "AU-4"), [rest])):
            g = self.sweep({"DV-2": ticket, "AU-4": ("/AU", "todo", AFTER)},
                           **{"timer.skipped": skipped, "module.backoff": rests})
            self.assertEqual(g.returncode, want, (ticket, rests, g.stdout))

    def test_sweep_doubt_goes_to_claude(self):
        self.assertEqual(self.sweep({}, **{"ticket.created": []}).returncode, 2)  # 지난 sweep이 없음 — 첫 실행
        self.assertEqual(self.sweep({"DV-2": ("/DV", "todo", AFTER)}, show={}).returncode, 2)  # 티켓을 못 엶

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
