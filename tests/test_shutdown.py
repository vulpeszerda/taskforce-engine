"""엔진 종료 — SIGTERM을 받으면 실행 중인 모듈과 SDK가 띄운 claude(다른 세션)·그 아래 셸까지 정리한다(issue #24)."""
import os
import signal
import subprocess
import sys
import time
import unittest

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 가짜 claude: 자기 pid와 백그라운드 손자(sleep) pid를 남기고 오래 잠든다.
FAKE_CLAUDE = """
#!/bin/bash
sleep 600 &
echo "$$ $!" > "{pids}"
sleep 600
"""

# SDK의 run_agent로 가짜 claude를 띄우는 모듈.
AGENT = f"""
#!{sys.executable}
import os, sys; sys.path.insert(0, {REPO!r})
from taskforce.sdk.claude import run_agent
with open("module.pid", "w") as f:
    f.write(str(os.getpid()))
run_agent("x", claude=os.path.abspath("fake-claude"))
"""


def _read(path):
    if not os.path.exists(path):
        return ""
    with open(path) as f:
        return f.read()


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Shutdown(unittest.TestCase):
    def test_sigterm_cleans_module_and_claude_tree(self):
        d, e = project()
        md, mp = module(d, "M", ["ask"], command=["./run"])
        pids_file = os.path.join(md, "claude.pids")
        script(md, "fake-claude", FAKE_CLAUDE.format(pids=pids_file))
        script(md, "run", AGENT)
        e.register(mp)
        e.send("@outer", "/M", "ask", {}, _trusted=True)
        env = dict(os.environ, PYTHONPATH=REPO)
        eng = subprocess.Popen([sys.executable, "-c", "from taskforce.cli import engine_main; engine_main()",
                                "run", d, "--beat", "0.2"], env=env, start_new_session=True)
        try:
            end = time.time() + 15
            while time.time() < end and not _read(pids_file).strip():
                time.sleep(0.1)
            pids = [int(x) for x in _read(pids_file).split()]
            pids.append(int(_read(os.path.join(md, "module.pid"))))
            self.assertTrue(all(_alive(p) for p in pids))

            eng.send_signal(signal.SIGTERM)
            self.assertEqual(eng.wait(timeout=15), 0)
            end = time.time() + 5
            while time.time() < end and any(_alive(p) for p in pids):
                time.sleep(0.1)
            self.assertEqual([p for p in pids if _alive(p)], [])
        finally:
            if eng.poll() is None:
                os.killpg(eng.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
