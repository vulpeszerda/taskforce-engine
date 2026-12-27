"""pip 설치만으로 tf 쓰기(issue #29) — SDK·코어 팩이 패키지에 들어 있고, 모듈은 엔진과 같은 파이썬을 쓴다."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from taskforce.core import Engine, TFError

from helpers import module, project, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# PATH의 python3로 tf를 부르는 스크립트 모듈 — PYTHONPATH 없이 돌아야 한다.
MOD = """
#!/bin/sh
exec python3 - <<'EOF'
import sys
import taskforce.sdk.agent_module
from taskforce.client import Client
c = Client()
t = c.call("next")
if t:
    c.call("take", id=t["id"])
    c.call("done", id=t["id"], result="ok")
    with open("proof.txt", "w") as f:
        f.write(sys.executable)
EOF
"""

PATH_MOD = """
#!/bin/sh
echo "$PATH" > path.txt
"""


class BundledPacks(unittest.TestCase):
    def test_install_by_name(self):
        d, e = project()
        self.assertEqual(sorted(Engine.bundled_packs()), ["AR", "AU", "DV", "LN", "Leader", "RV", "ST"])
        e.install("Leader")
        home = os.path.join(d, ".taskforce", "homes", "Leader")
        self.assertTrue(os.path.isfile(os.path.join(home, "MODULE.md")))
        self.assertTrue(e.store.module("Leader"))
        with self.assertRaises(TFError):
            e.install("NoSuchPack")

    def test_install_by_path_still_works(self):
        d, e = project()
        md, _ = module(d, "M", ["ask"])
        e.install(md)
        self.assertTrue(e.store.module("M"))

    def test_runner_puts_engine_python_first_on_path(self):
        from taskforce.runner import Runner
        d, e = project()
        md, mp = module(d, "M", ["ask"])
        script(md, "run", PATH_MOD)
        e.register(mp)
        r = Runner(e, "unix:/nonexistent")
        rid = r.start("M")
        r.procs[rid]["proc"].wait(timeout=10)
        r.procs[rid]["out"].close()
        r.procs[rid]["err"].close()
        with open(os.path.join(md, "path.txt")) as f:
            self.assertEqual(f.read().split(os.pathsep)[0], os.path.dirname(sys.executable))


class PipInstall(unittest.TestCase):
    """임시 venv에 pip install . → taskforce init → 이름으로 팩 설치 → 스크립트 모듈이 티켓 처리."""

    def _pip(self, venv):
        py = os.path.join(venv, "bin", "python")
        base = [py, "-m", "pip", "install", "-q", "--no-deps", REPO]
        for extra in ([], ["--no-build-isolation"]):  # 네트워크가 없으면 시스템 setuptools로 빌드
            r = subprocess.run(base + extra, capture_output=True, text=True)
            if r.returncode == 0:
                return
        self.skipTest("pip install 불가(네트워크·setuptools 없음): " + r.stderr[-300:])

    def test_pip_install_and_run(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="tf-pip-"))  # macOS의 /var → /private/var
        venv = os.path.join(tmp, "venv")
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", venv], check=True)
        self._pip(venv)
        bin_ = os.path.join(venv, "bin")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH" and not k.startswith("TF_")}
        run = lambda *a: subprocess.run(list(a), cwd=tmp, env=env, capture_output=True, text=True, check=True).stdout

        # 설치본이 소스 트리가 아니라 venv에서 온다 + SDK 포함
        where = run(os.path.join(bin_, "python"), "-c", "import taskforce.sdk.agent_module as m; print(m.__file__)")
        self.assertTrue(where.strip().startswith(venv), where)

        proj = os.path.join(tmp, "proj")
        os.makedirs(proj)
        run(os.path.join(bin_, "taskforce"), "init", proj)
        run(os.path.join(bin_, "taskforce"), "install", proj, "Leader")
        self.assertTrue(os.path.isdir(os.path.join(proj, ".taskforce", "homes", "Leader", "notes")))

        md, _ = module(tmp, "M", ["ask"])
        script(md, "run", MOD)
        run(os.path.join(bin_, "taskforce"), "install", proj, md)
        run(os.path.join(bin_, "python"), "-c",
            f"from taskforce.core import Engine; Engine({proj!r}).send('@outer', '/M', 'ask', {{}}, _trusted=True)")

        eng = subprocess.Popen([os.path.join(bin_, "taskforce"), "run", proj, "--beat", "0.2"], cwd=tmp, env=env,
                               start_new_session=True)
        proof = os.path.join(proj, ".taskforce", "homes", "M", "proof.txt")
        try:
            end = time.time() + 20
            while time.time() < end and not os.path.exists(proof):
                time.sleep(0.1)
            self.assertTrue(os.path.exists(proof), "스크립트 모듈이 티켓을 처리하지 못함")
            with open(proof) as f:
                self.assertEqual(os.path.dirname(f.read().strip()), bin_)
        finally:
            eng.send_signal(signal.SIGTERM)
            try:
                eng.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(eng.pid, signal.SIGKILL)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
