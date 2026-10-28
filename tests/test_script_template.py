"""스크립트 모듈 템플릿(docs/templates/script-module/) — improve는 판단하지 않고 코드 담당에 넘긴다(issue #98, MODULES 0-2)."""
import importlib.util
import os
import shutil
import tempfile
import unittest

from taskforce import manifest

TEMPLATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "templates", "script-module")


class FakeClient:
    def __init__(self, tickets):
        self.queue, self.calls = list(tickets), []

    def call(self, op, **args):
        self.calls.append((op, args))
        if op == "next":
            return self.queue.pop(0) if self.queue else None
        if op == "send":
            return "DV-1"
        return None


class ScriptTemplateTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="tf-script-")
        shutil.copytree(TEMPLATE, self.home, dirs_exist_ok=True)
        spec = importlib.util.spec_from_file_location("script_template_main", os.path.join(self.home, "main.py"))
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.cwd = os.getcwd()
        os.chdir(self.home)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.home, ignore_errors=True)

    def run_with(self, tickets):
        c = FakeClient(tickets)
        self.mod.Client = lambda: c
        return self.mod.main(), c

    def test_manifest_loads_and_accepts_improve(self):
        m = manifest.load(os.path.join(self.home, "module.toml"))
        self.assertIn("improve", m["accepts"])
        self.assertIn("work", m["accepts"])

    def test_improve_forwarded_to_code_owner_from_charter(self):
        t = {"id": "XX-1", "kind": "improve", "title": "개선 제안", "body": "## 관찰\n\no",
             "data": {"observation": "o", "suggestion": "s"}}
        code, c = self.run_with([t])
        self.assertEqual(code, 0)
        self.assertIn(("send", {"to": "/DV", "kind": "improve", "title": t["title"], "body": t["body"],
                                "data": t["data"], "refs": ["XX-1"]}), c.calls)
        done = [a for op, a in c.calls if op == "done"]
        self.assertEqual(done[0]["id"], "XX-1")
        self.assertIn("/DV", done[0]["result"])

    def test_missing_owner_drops_improve(self):
        with open("CHARTER.md", "w", encoding="utf-8") as f:
            f.write("# R&R\n")
        code, c = self.run_with([{"id": "XX-2", "kind": "improve", "title": "개선 제안", "body": "본문", "data": {}}])
        self.assertEqual(code, 1)
        self.assertFalse([1 for op, _ in c.calls if op == "send"])
        self.assertTrue([1 for op, a in c.calls if op == "drop" and a["id"] == "XX-2"])


if __name__ == "__main__":
    unittest.main()
