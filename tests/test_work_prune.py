"""모듈 work/ 임시 파일 보존 기한(issue #498) — 실행 시작 때 work/ 바로 아래 7일 지난 파일만 지운다."""
import os
import time
import unittest

from taskforce.runner import WORK_KEEP_DAYS, Runner, prune_work

from helpers import module, project


def _touch(path, age_days):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("x")
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


class PruneWork(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "EW", ["ops"], command=["true"])[1])
        self.home = self.e.home("EW")
        w = os.path.join(self.home, "work")
        _touch(os.path.join(w, "old.json"), WORK_KEEP_DAYS + 1)
        _touch(os.path.join(w, "new.json"), 1)
        _touch(os.path.join(w, "wt", "issue-1", "old.py"), WORK_KEEP_DAYS + 30)
        _touch(os.path.join(self.home, "notes", "old.md"), WORK_KEEP_DAYS + 30)
        old_dir = os.path.join(w, "clone")
        os.makedirs(old_dir)
        t = time.time() - (WORK_KEEP_DAYS + 30) * 86400
        os.utime(old_dir, (t, t))

    def remaining(self):
        out = []
        for root, dirs, files in os.walk(self.home):
            out += [os.path.relpath(os.path.join(root, f), self.home) for f in files]
            out += [os.path.relpath(os.path.join(root, d), self.home) + "/" for d in dirs]
        return set(out)

    def check_kept(self):
        left = self.remaining()
        self.assertNotIn("work/old.json", left)
        for keep in ("work/new.json", "work/wt/issue-1/old.py", "work/clone/", "notes/old.md"):
            self.assertIn(keep, left)

    def test_prune_only_old_top_level_files(self):
        self.assertEqual(prune_work(self.home), ["old.json"])
        self.check_kept()

    def test_no_work_dir(self):
        self.assertEqual(prune_work(os.path.join(self.dir, "nowhere")), [])

    def test_run_start_prunes_and_records(self):
        r = Runner(self.e, "127.0.0.1:0")
        rid = r.start("EW")
        p = r.procs[rid]
        p["proc"].wait()
        p["out"].close()
        p["err"].close()
        self.check_kept()
        ev = self.e.observe("@outer", type_prefix="run.work_pruned")
        self.assertEqual([(x["module"], x["count"]) for x in ev], [("EW", 1)])


if __name__ == "__main__":
    unittest.main()
