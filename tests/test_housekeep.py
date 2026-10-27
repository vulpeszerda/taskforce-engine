"""보존 정리와 tickets.db 백업 (issue #5) — OPERATIONS D12."""
import json
import os
import sqlite3
import time
import unittest

from taskforce.core import TFError, _now_iso

from helpers import module, project

DAY = 86400


class Housekeep(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "incident"])[1])
        self.e.register(module(self.dir, "ST", ["record"])[1])
        self.now = time.time()

    def _close(self, tid, age_days):
        self.e.next("/ST")
        self.e.take("/ST", tid)
        self.e.done("/ST", tid, "ok")
        self.e.store.db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (self.now - age_days * DAY, tid))

    def test_events_older_than_90d_pruned(self):
        with open(self.e.events_path, "w", encoding="utf-8") as f:
            for age in (100, 91, 10, 0):
                f.write(json.dumps({"at": _now_iso(self.now - age * DAY), "type": "x", "age": age}) + "\n")
            f.write("깨진 줄\n")
        out = self.e.housekeep(self.now, force=True)
        self.assertEqual(out["events_pruned"], 2)
        with open(self.e.events_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertIn("깨진 줄", lines)
        ages = [json.loads(l).get("age") for l in lines if l.startswith("{")]
        self.assertEqual(ages[:2], [10, 0])

    def test_attachment_kept_while_referenced(self):
        old_ref = self.e.attach_put("/Leader", b"old")
        live_ref = self.e.attach_put("/Leader", b"live")
        recent_ref = self.e.attach_put("/Leader", b"recent")
        t_old = self.e.send("/Leader", "/ST", "record", {}, attachments=[old_ref])
        self._close(t_old, 31)
        self.e.send("/Leader", "/ST", "record", {}, attachments=[live_ref])  # 아직 열려 있음
        t_rec = self.e.send("/Leader", "/ST", "record", {}, attachments=[recent_ref])
        self.e.store.db.execute("UPDATE tickets SET status='done', updated_at=? WHERE id=?", (self.now - 5 * DAY, t_rec))
        self.e.store.db.execute("UPDATE attachments SET created_at=?", (self.now - 60 * DAY,))
        out = self.e.housekeep(self.now, force=True)
        self.assertEqual(out["attachments_pruned"], 1)
        with self.assertRaisesRegex(TFError, "정리된 첨부"):
            self.e.attach_get("/Leader", old_ref)
        self.assertEqual(self.e.attach_get("/Leader", live_ref), b"live")
        self.assertEqual(self.e.attach_get("/Leader", recent_ref), b"recent")

    def test_orphan_attachment_by_age(self):
        fresh = self.e.attach_put("/Leader", b"fresh")
        stale = self.e.attach_put("/Leader", b"stale")
        self.e.store.db.execute("UPDATE attachments SET created_at=? WHERE hash=?",
                                (self.now - 40 * DAY, stale.split(":")[1]))
        self.assertEqual(self.e.housekeep(self.now, force=True)["attachments_pruned"], 1)
        self.assertEqual(self.e.attach_get("/Leader", fresh), b"fresh")

    def test_backup_daily_and_rotation(self):
        self.e.send("@outer", "/Leader", "directive", {"text": "hi"})
        names = []
        for i in range(9):
            out = self.e.housekeep(self.now + i * DAY)
            names.append(out["backup"])
        self.assertNotIn("backup", self.e.housekeep(self.now + 8 * DAY + 3600))  # 하루 안 됐으면 건너뜀
        kept = sorted(f for f in os.listdir(self.e.backup_dir) if f.endswith(".db"))
        self.assertEqual(kept, sorted(names[-7:]))
        c = sqlite3.connect(os.path.join(self.e.backup_dir, kept[-1]))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 1)
        c.close()

    def test_heartbeat_runs_housekeep(self):
        self.e.tick_time(1)
        self.assertTrue(os.listdir(self.e.backup_dir))
        self.assertTrue(self.e.store.meta_get("housekeep_at"))


if __name__ == "__main__":
    unittest.main()
