"""칸 나누기와 기기 전체 Claude 세션 상한(issue #247) — 칸은 모듈 이름 순이 아니라 우선순위 → 오래 기다린 순,
Claude 세션은 이 기기의 모든 tf 인스턴스가 슬롯(flock) 하나씩 잡아 상한을 나눠 쓴다."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import module, project, script
from taskforce.runner import Runner
from taskforce.sdk import agent_module
from taskforce.sdk import claude as sdk

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOLD = "#!/bin/sh\nwhile [ ! -f go ]; do sleep 0.05; done\n"
AGENT = ["python3", "-m", "taskforce.sdk.agent_module"]


def _wait(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Slots(unittest.TestCase):
    """슬롯 폴더를 테스트마다 따로 — 상한은 폴더의 config.toml max."""

    def setUp(self):
        d = tempfile.mkdtemp(prefix="tf-slots-")
        p = mock.patch.dict(os.environ, {"TASKFORCE_CLAUDE_SLOTS": d})
        p.start()
        self.addCleanup(p.stop)
        self.dir = d

    def set_max(self, n):
        with open(os.path.join(self.dir, "config.toml"), "w") as f:
            f.write(f"max = {n}\n")


class SlotFiles(Slots):
    def test_default_is_ten(self):
        self.assertEqual(sdk.max_sessions(), 10)
        self.set_max(3)
        self.assertEqual(sdk.max_sessions(), 3)

    def test_cap_and_release(self):
        self.set_max(2)
        a, b = sdk.take_slot(), sdk.take_slot()
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertIsNone(sdk.take_slot())  # 다 참
        self.assertEqual(sdk.held_slots(), [os.getpid(), os.getpid()])
        a.close()
        self.assertEqual(len(sdk.held_slots()), 1)
        c = sdk.take_slot()
        self.assertIsNotNone(c)
        b.close()
        c.close()

    def test_killed_holder_releases(self):
        """잡은 프로세스가 강제로 죽어도 슬롯이 풀린다."""
        self.set_max(1)
        code = (f"import sys, time; sys.path.insert(0, {REPO!r})\n"
                "from taskforce.sdk import claude\n"
                "s = claude.take_slot(); print('held' if s else 'none', flush=True); time.sleep(60)\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, env=dict(os.environ))
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.assertEqual(p.stdout.readline().strip(), b"held")
        self.assertEqual(sdk.held_slots(), [p.pid])
        self.assertIsNone(sdk.take_slot())
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        self.assertEqual(sdk.held_slots(), [])
        s = sdk.take_slot()
        self.assertIsNotNone(s)
        s.close()

    def test_full_is_tempfail_not_failure(self):
        """슬롯이 없으면 claude를 띄우지 않고 busy — 모듈은 75로 끝나 실패 횟수에 들지 않는다."""
        self.set_max(0)
        res = sdk.run_agent("hi", claude=sys.executable)
        self.assertEqual(res.failure, "busy")
        self.assertEqual(res.retry_after, sdk.SLOT_RETRY)
        self.assertEqual(agent_module.exit_code(res), 75)


class Order(Slots):
    def setUp(self):
        super().setUp()
        self.runners = []

    def tearDown(self):
        for r in self.runners:
            for p in r.procs.values():
                open(os.path.join(r.e.home(p["module"]), "go"), "w").close()
            _wait(lambda: (r.poll() or True) and not r.procs)

    def _setup(self, mods, cap):
        d, e = project()
        for mid, (conc, cmd) in mods.items():
            md, mp = module(d, mid, ["ask"], concurrency=conc, command=cmd)
            script(md, "run", HOLD)
            e.register(mp)
        e.cfg["max_concurrency"] = cap
        r = Runner(e, "unix:/nonexistent")
        self.runners.append(r)
        return d, e, r

    def test_priority_beats_name(self):
        """알파벳 앞쪽 모듈에 P2가 많아도 뒤쪽 모듈의 P1이 먼저 뜬다."""
        _, e, r = self._setup({"A": (3, None), "Z": (1, None)}, cap=1)
        for _ in range(3):
            e.send("@outer", "/A", "ask", {}, priority="P2", _trusted=True)
        e.send("@outer", "/Z", "ask", {}, priority="P1", _trusted=True)
        r.dispatch()
        self.assertEqual(r.running_modules(), {"Z"})

    def test_older_first_on_tie(self):
        _, e, r = self._setup({"A": (1, None), "Z": (1, None)}, cap=1)
        e.send("@outer", "/Z", "ask", {}, priority="P2", _trusted=True)
        e.send("@outer", "/A", "ask", {}, priority="P2", _trusted=True)
        r.dispatch()
        self.assertEqual(r.running_modules(), {"Z"})

    def test_script_module_uses_no_slot(self):
        """Claude 슬롯이 하나도 없어도 스크립트 모듈은 뜨고, claude 모듈은 기다린다(티켓을 쥐지 않음)."""
        self.set_max(0)
        _, e, r = self._setup({"A": (1, AGENT), "S": (1, None)}, cap=4)
        e.send("@outer", "/A", "ask", {}, priority="P1", _trusted=True)
        e.send("@outer", "/S", "ask", {}, priority="P2", _trusted=True)
        r.dispatch()
        self.assertEqual(r.running_modules(), {"S"})
        self.assertEqual(e.work_count("A"), 1)

    def test_which_modules_use_claude(self):
        d, e, r = self._setup({"A": (1, AGENT), "G": (1, AGENT), "S": (1, None)}, cap=4)
        with open(os.path.join(e.home("G"), "agent.toml"), "w") as f:
            f.write('backend = "grok"\n')
        run = lambda m: e.store.module(m)["manifest"]["run"]  # noqa: E731
        self.assertEqual([r.uses_claude(m, run(m)) for m in ("A", "G", "S")], [True, False, False])

    def test_free_counts_other_instances(self):
        """다른 프로세스(다른 인스턴스)가 잡은 슬롯은 빼고 센다 — 합계가 상한을 넘지 않는다."""
        self.set_max(3)
        _, _, r = self._setup({}, cap=4)
        self.assertEqual(r.claude_free(), 3)
        held = sdk.take_slot()  # 이 테스트 프로세스 = 엔진의 실행이 아닌 다른 프로세스
        self.assertEqual(r.claude_free(), 2)
        held.close()
        self.assertEqual(r.claude_free(), 3)


if __name__ == "__main__":
    unittest.main()
