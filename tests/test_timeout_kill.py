"""시간 제한으로 끊을 때 모듈이 따로 세션으로 띄운 자식(claude)까지 끝난다(issue #337)."""
import os
import sys
import time
import unittest

from taskforce.runner import Runner

from helpers import module, project, script


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TimeoutKill(unittest.TestCase):
    def test_timeout_lets_module_stop_its_own_session_child(self):
        d, e = project()
        e.register(module(d, "Leader", ["directive", "decision", "report", "incident"])[1])
        md, p = module(d, "W", ["job"])
        pid_file = os.path.join(d, "child.pid")
        # SDK(sdk/claude.py)처럼 자식을 따로 세션으로 띄우고, SIGTERM을 받으면 그 자식을 정리한다
        script(md, "run", f"""
            #!{sys.executable}
            import os, signal, subprocess, sys, time
            child = subprocess.Popen(["sleep", "60"], start_new_session=True)
            with open({pid_file!r}, "w") as f:
                f.write(str(child.pid))
            def _exit(signum, frame):
                child.kill()
                child.wait()
                sys.exit(128 + signum)
            signal.signal(signal.SIGTERM, _exit)
            time.sleep(60)
        """)
        e.register(p)
        e.send("/Leader", "/W", "job", {})
        r = Runner(e, "unix:/nonexistent")
        rid = r.start("W")
        end = time.time() + 10
        while not os.path.exists(pid_file) and time.time() < end:
            time.sleep(0.05)
        with open(pid_file) as f:
            child = int(f.read())
        self.assertTrue(_alive(child))
        r.procs[rid]["timeout"] = 0.01
        r.poll()
        self.assertNotIn(rid, r.procs)
        self.assertFalse(_alive(child))
        evs = [ev for ev in e.events_after(0) if ev["type"] == "run.timeout"]
        self.assertEqual([ev["run"] for ev in evs], [rid])


if __name__ == "__main__":
    unittest.main()
