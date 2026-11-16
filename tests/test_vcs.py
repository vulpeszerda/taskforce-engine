"""설정 영역 자동 커밋 (issue #403) — 운영 중 바뀌는 층 설정·홈 파일을 인스턴스 레포에 남긴다."""
import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from taskforce import upgrade
from taskforce.core import VCS_EVERY, Engine

from helpers import module, project


def git(d, *args):
    return subprocess.run(["git", "-C", d, *args], capture_output=True, text=True, check=True).stdout


def write(path, text="x\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def events(e, prefix):
    with open(e.events_path, encoding="utf-8") as f:
        return [x for x in map(json.loads, f) if x["type"].startswith(prefix)]


class Commit(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        git(self.dir, "init", "-q")
        self.e.register(module(self.dir, "Leader", ["directive", "incident"])[1])
        self.st, man = module(self.dir, "ST", ["record"])
        self.e.register(man)
        for f in ("MODULE.md", "knowledge/a.md", "tools/t.py", "notes/n.md", "work/w.txt", "tools/__pycache__/t.pyc"):
            write(os.path.join(self.st, f))

    def committed(self):
        return set(git(self.dir, "ls-files").split())

    def test_run_end_commits_area_with_module_and_ticket(self):
        tid = self.e.send("/Leader", "/ST", "record", "기록해 줘", title="기록")
        self.e.take("/ST", tid, run_id="R-1")
        out = self.e.vcs_run_ended("R-1", "/ST")
        self.assertTrue(out and out["commit"])
        files = self.committed()
        for f in ("modules/ST/MODULE.md", "modules/ST/knowledge/a.md", "modules/ST/tools/t.py",
                  "modules/ST/module.toml", ".taskforce/config.toml"):
            self.assertIn(f, files)
        self.assertFalse({f for f in files if "/notes/" in f or "/work/" in f or "__pycache__" in f
                          or "tickets.db" in f or "events.jsonl" in f})
        log = git(self.dir, "log", "-1", "--format=%an|%s")
        self.assertEqual(log, f"/ST|/ST: 실행 R-1 — {tid} record\n")
        self.assertIsNone(self.e.vcs_run_ended("R-1", "/ST"))  # 바뀐 것 없음
        self.assertTrue(events(self.e, "vcs.committed"))

    def test_deletion_and_untouched_human_files(self):
        self.e.vcs_commit("/DV", "처음")
        write(os.path.join(self.dir, "docs/draft.md"))  # 사람이 작업 중인 다른 파일
        write(os.path.join(self.dir, "staged.md"))
        git(self.dir, "add", "staged.md")
        os.remove(os.path.join(self.st, "knowledge/a.md"))
        self.assertTrue(self.e.vcs_commit("/ST", "지움"))
        files = self.committed()
        self.assertNotIn("modules/ST/knowledge/a.md", files)
        self.assertNotIn("docs/draft.md", files)
        self.assertNotIn(" staged.md", git(self.dir, "show", "--stat", "--format=", "HEAD"))
        self.assertIn("A  staged.md", git(self.dir, "status", "--porcelain"))  # 사람이 올려 둔 것은 그대로

    def test_tick_commits_human_change_as_outer_when_idle(self):
        self.e.vcs_commit("/DV", "처음")
        with open(os.path.join(self.dir, ".taskforce", "config.toml"), "a") as f:
            f.write("# 사람이 고침\n")
        now = time.time()
        self.assertTrue(self.e.vcs_tick(now))
        self.assertEqual(git(self.dir, "log", "-1", "--format=%an"), "@outer\n")
        write(os.path.join(self.dir, ".taskforce", "rules.md"))
        self.assertIsNone(self.e.vcs_tick(now + 1))  # 주기 안
        self.e.store.db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,last_alive_at,status) "
                                "VALUES('R-9','/ST','oneshot','h',0,0,'running')")
        self.assertIsNone(self.e.vcs_tick(now + VCS_EVERY + 1))  # 실행 중이면 그 실행 끝에 담는다

    def test_upgrade_switch_commits_area_beside_db_backup(self):
        self.e._upgrade_marker({"from": "a" * 40, "to": "b" * 40, "by": "/DV", "commits": [], "packs": {}, "migrations": []})
        with mock.patch.object(upgrade, "verify", lambda project: None):
            r = self.e.upgrade_switch()
        self.assertEqual(r["config_commit"], git(self.dir, "rev-parse", "HEAD").strip())
        self.assertEqual(git(self.dir, "log", "-1", "--format=%an|%s"), "@engine|@engine: 업그레이드 aaaaaaa → bbbbbbb 직전 설정 영역\n")
        self.assertEqual(self.e._upgrade_marker()["config_commit"], r["config_commit"])

    def test_home_with_own_git_skipped(self):
        git(self.st, "init", "-q")
        self.e.vcs_commit("/DV", "처음")
        self.assertFalse({f for f in self.committed() if f.startswith("modules/ST/")})
        self.assertEqual([x["home"] for x in events(self.e, "vcs.home_skipped")], ["modules/ST"])
        reason = events(self.e, "vcs.home_skipped")[0]["reason"]  # 누가 무엇을 하나까지 알린다(issue #410)
        self.assertIn("사람이 보관한 뒤 지워야", reason)
        self.assertIn(f"git -C {self.st} bundle create {self.st}.git-backup.bundle --all", reason)
        self.assertIn(f"rm -rf {self.st}/.git", reason)
        self.assertTrue(os.path.isdir(os.path.join(self.st, ".git")))  # 엔진은 지우지 않는다
        self.e.vcs_commit("/DV", "다시")
        self.assertEqual(len(events(self.e, "vcs.home_skipped")), 1)  # 한 번만 알린다


class Off(unittest.TestCase):
    def test_no_repo(self):
        d, e = project()
        e.register(module(d, "ST", ["record"])[1])
        self.assertIsNone(e.vcs_commit("/ST", "x"))
        self.assertIsNone(e.vcs_snapshot("@engine", "x"))
        self.assertEqual(len(events(e, "vcs.off")), 1)

    def test_inside_outer_repo(self):
        outer = tempfile.mkdtemp(prefix="tf-outer-")
        git(outer, "init", "-q")
        inner = os.path.join(outer, "sub")
        e = Engine.init(inner)
        self.assertIsNone(e.vcs_commit("/ST", "x"))
        self.assertEqual(git(outer, "status", "--porcelain", "--ignored=no").strip(), "?? sub/")


if __name__ == "__main__":
    unittest.main()
