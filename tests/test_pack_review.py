"""검수 모듈 팩 RV(issue #339 1단계) — 새 상태 없이 지금 있는 블로커·refs만으로 검수가 돈다."""
import os
import tomllib
import unittest

from taskforce.core import Engine, TFError

from helpers import module, playbook, project


class ReviewPack(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "report"]), ("DV", ["build"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.e.install("RV")
        self.work = self.e.send("/Leader", "/DV", "build", "파란색으로", title="버튼을 고친다")
        self.e.take("/DV", self.work)

    def review(self):
        data = {"original": self.work, "changes": ["https://github.com/o/r/pull/1"]}
        return self.e.send("/DV", "/RV", "review", "증거", title="검수 부탁", data=data,
                           refs=[self.work], blocks=self.work)

    def test_verdict_comes_back_through_blocker(self):
        for verdict in ("불합격 — 색이 다르다", "합격 — 요구를 모두 채웠다"):
            r = self.review()
            self.assertIsNone(self.e.next("/DV"))  # 검수가 끝나기 전에는 다시 오지 않는다
            self.assertEqual(self.e.get("/RV", self.work)["title"], "버튼을 고친다")  # refs로 원문을 연다
            self.e.take("/RV", r)
            self.e.done("/RV", r, verdict)
            self.assertEqual(self.e.next("/DV")["id"], self.work)  # 불합격이어도 닫히지 않고 만든 모듈로 돌아온다
            self.e.take("/DV", self.work)
            log = self.e.get("/RV", self.work)["log"]
            self.assertIn(verdict, str([x for x in log if "blocker_resolved" in str(x)][-1]))
        self.assertIn("불합격 — 색이 다르다", str(log))  # 앞선 불합격이 남아 두 번째인지 셀 수 있다

    def test_review_needs_original_and_changes(self):
        for data in ({}, {"original": self.work}, {"changes": ["x"]}, {"original": "", "changes": ["x"]}):
            with self.assertRaisesRegex(TFError, "original|changes"):
                self.e.send("/DV", "/RV", "review", "증거", title="검수 부탁", data=data)

    def test_reviewer_only_reads_github(self):
        with open(os.path.join(Engine.pack_path("RV"), "agent.toml"), "rb") as f:
            allowed = tomllib.load(f)["allowed_tools"]
        gh = [t for t in allowed if t.startswith("Bash(") and t != "Bash(tf:*)"]
        self.assertEqual(gh, ["Bash(gh issue view:*)", "Bash(gh pr view:*)", "Bash(gh pr diff:*)", "Bash(gh pr checks:*)"])
        self.assertIn("불합격도 done이다", playbook("RV"))

    def test_dv_and_leader_packs_call_reviewer_only_if_installed(self):  # issue #339 3단계
        cmd = next(x.strip() for x in playbook("RV").splitlines() if x.startswith("`tf send /RV review"))
        dv = playbook("DV")
        self.assertIn(cmd, dv)  # RV가 알려 주는 명령과 DV가 쓰는 명령이 같다
        self.assertIn("`tf dir`에 /RV가 있을 때만", dv)
        self.assertIn("RV가 없으면 구현한", dv)  # 없으면 #542의 서브에이전트 검수 그대로
        leader = playbook("Leader")
        self.assertIn("`tf dir`에 /RV(검수)가 있고", leader)
        self.assertIn("/RV의 두 번째 불합격", leader)


if __name__ == "__main__":
    unittest.main()
