"""코어 팩 Leader의 성장 점검 사전 확인(issue #355) — 새 신호가 있을 때만 /AR에 growth-check를 보낸다."""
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

PREV = "2026-11-02T10:00:00+09:00"
AFTER = "2026-11-05T12:00:00+09:00"
AT = "2026-11-09T10:00:00+09:00"


def pack_toml(module, name):
    with open(os.path.join(Engine.PACKS_DIR, module, name), "rb") as f:
        return tomllib.load(f)


def group(to, kind, run_min=0, received=1, open_=0, p90=None, n=0):
    return {"to": to, "kind": kind, "run_min": run_min, "received": received, "open": open_,
            "wait_min": {"p50": p90, "p90": p90, "n": n}}


class GrowthGate(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        with open(os.path.join(self.bin, "tf"), "w") as f:  # 가짜 tf — observe·dir은 fake.json에서, send는 기록
            f.write(f"#!{sys.executable}\nimport json, sys\na = sys.argv[1:]\nfk = json.load(open('fake.json'))\n"
                    "if a[0] == 'send':\n    open('sent.json', 'a').write(json.dumps(a) + '\\n'); print(json.dumps({'id': 'AR-1'}))\n"
                    "elif a[0] == 'dir':\n    print(json.dumps(fk['dir']))\n"
                    "elif '--stats' in a:\n    print(json.dumps(fk['stats']))\n"
                    "else:\n    print(json.dumps(fk['created']))\n")
        os.chmod(os.path.join(self.bin, "tf"), 0o755)
        self.created = [{"from": "@timer", "to": "/Leader", "kind": "growth-check", "ticket": "LEADER-5", "at": PREV},
                        {"from": "@timer", "to": "/Leader", "kind": "growth-check", "ticket": "LEADER-9", "at": AT}]
        self.dir = [{"address": "/DV", "concurrency": 2, "accepts": {"build": {}, "ops": {}, "improve": {}}},
                    {"address": "/AR", "concurrency": 1, "accepts": {"design-request": {}, "improve": {}}}]
        self.stats = {"groups": [group("/DV", "build", run_min=80), group("/AR", "design-request", run_min=20)]}

    def gate(self):
        with open(os.path.join(self.home, "fake.json"), "w") as f:
            json.dump({"created": self.created, "dir": self.dir, "stats": self.stats}, f)
        t = {"id": "LEADER-9", "from_addr": "@timer", "kind": "growth-check", "data": {"scheduled_at": AT}}
        env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"], "TF_ADDR": "/Leader"}
        cmd = gate_command(pack_toml("Leader", "agent.toml")["gates"]["growth-check"])
        return subprocess.run(cmd, cwd=self.home, input=json.dumps(t), capture_output=True, text=True, env=env)

    def sent(self):
        p = os.path.join(self.home, "sent.json")
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(line) for line in f]

    def test_pack_contract(self):
        self.assertIn("growth-check", {t["name"] for t in pack_toml("Leader", "module.toml")["timers"]})
        acc = {a["kind"]: a["schema"] for a in pack_toml("AR", "module.toml")["accepts"]}
        with open(os.path.join(Engine.PACKS_DIR, "AR", acc["growth-check"])) as f:
            self.assertEqual(json.load(f)["required"], ["signals"])

    def test_new_signal_sends_once(self):
        self.created.append({"from": "/Leader", "to": "/DV", "kind": "build", "ticket": "DV-7", "at": AFTER})
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        [s] = self.sent()
        self.assertEqual(s[1:3], ["/AR", "growth-check"])
        data = json.loads(s[s.index("--data") + 1])
        self.assertEqual(data["window"], {"since": PREV, "until": AT})
        self.assertEqual([x["key"] for x in data["signals"]], ["share:/DV"])
        self.assertTrue(data["signals"][0]["new"])
        self.assertEqual(s[s.index("--refs") + 1], "DV-7")
        self.assertIn("share:/DV", s[s.index("--title") + 1])
        # 같은 신호가 계속돼도 다시 보내지 않는다
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("새 신호 없음", g.stdout)
        # 동시 실행 수가 바뀌면 새 신호
        self.dir[0]["concurrency"] = 7
        self.assertEqual(self.gate().returncode, 0)
        data = json.loads(self.sent()[-1][self.sent()[-1].index("--data") + 1])
        self.assertEqual([x["key"] for x in data["signals"] if x.get("new")], ["conc:/DV:2→7"])

    def test_wait_kinds_human_signals(self):
        self.stats = {"groups": [group("/DV", "build", run_min=10, p90=150, n=3), group("/AR", "design-request", run_min=10),
                                 group("/LN", "note", run_min=10, open_=5)]}
        self.dir.append({"address": "/LN", "concurrency": 1, "accepts": dict.fromkeys(["a", "b", "c", "d", "e", "improve"], {})})
        for i in range(3):  # 사람이 시작한 trace 셋에서 /DV ops가 나옴 — directive는 세지 않는다
            self.created += [{"from": "@outer", "to": "/Leader", "kind": "directive", "ticket": f"LEADER-{20 + i}",
                              "trace": f"/:LEADER-{20 + i}", "at": AFTER},
                             {"from": "/Leader", "to": "/DV", "kind": "ops", "ticket": f"DV-{30 + i}",
                              "trace": f"/:LEADER-{20 + i}", "at": AFTER}]
        g = self.gate()
        self.assertEqual(g.returncode, 0, g.stdout)
        s = self.sent()[0]
        keys = {x["key"] for x in json.loads(s[s.index("--data") + 1])["signals"]}
        self.assertEqual(keys, {"wait:/DV:build", "wait:/LN:note", "kinds:/LN:5", "human:/DV:ops"})
        self.assertNotIn("human:/Leader:directive", keys)

    def test_quiet_and_doubt(self):
        self.stats = {"groups": [group("/DV", "build", run_min=40), group("/AR", "design-request", run_min=60),
                                 group("/LN", "note", run_min=10)]}
        self.stats["groups"][1]["run_min"] = 40
        g = self.gate()  # 쏠림 없음(40/90) — 신호 없음
        self.assertEqual(g.returncode, 0, g.stdout)
        self.assertEqual(self.sent(), [])
        self.created = [{"ticket": f"X-{i}", "at": AFTER} for i in range(10000)]  # 상한에 닿음 — claude에게
        g = self.gate()
        self.assertNotEqual(g.returncode, 0, g.stdout)
        self.assertEqual(self.sent(), [])

    def test_empty_input_fails(self):
        # 입력을 못 읽어 비었으면 "새 신호 없음"(0)이 아니라 실패(1)로 claude에게 넘긴다
        good = (self.stats, self.created, self.dir)
        for name, change in [("stats 빔", lambda: setattr(self, "stats", {})),
                             ("groups 없음", lambda: setattr(self, "stats", {"groups": []})),
                             ("run_min 합 0", lambda: setattr(self, "stats", {"groups": [group("/DV", "build")]})),
                             ("created 빔", lambda: setattr(self, "created", [])),
                             ("dir 빔", lambda: setattr(self, "dir", []))]:
            with self.subTest(name):
                self.stats, self.created, self.dir = good
                change()
                g = self.gate()
                self.assertEqual(g.returncode, 1, g.stdout)
                self.assertNotIn("새 신호 없음", g.stdout)
                self.assertEqual(self.sent(), [])


if __name__ == "__main__":
    unittest.main()
