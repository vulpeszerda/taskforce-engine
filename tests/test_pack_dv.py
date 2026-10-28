"""코어 팩 DV(issue #55) — 기본 도구는 issue 등록까지만, 코드 저장소 작업은 선택 절로만 적혀 있다."""
import os
import tomllib
import unittest

from taskforce.core import Engine

DV = os.path.join(Engine.PACKS_DIR, "DV")


class PackDV(unittest.TestCase):
    def test_default_tools_stay_issue_only(self):
        with open(os.path.join(DV, "agent.toml"), "rb") as f:
            tools = tomllib.load(f)["allowed_tools"]
        self.assertIn("Bash(gh issue:*)", tools)
        for t in tools:  # 선택 절 도구는 주석으로만 — 기본으로 열리지 않는다
            self.assertFalse(t.startswith(("Bash(git:", "Bash(gh pr:")), t)

    def test_module_md_rules(self):
        with open(os.path.join(DV, "MODULE.md")) as f:
            text = f.read()
        for s in ("depends-on: #N", "issue 등록뿐", "선택 절", "worktree add", "rebase origin/main",
                  "tf restart", "needs-human", "새 모듈 설치", "update_contract"):
            self.assertIn(s, text)


if __name__ == "__main__":
    unittest.main()
