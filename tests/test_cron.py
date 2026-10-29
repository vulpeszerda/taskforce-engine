"""정기 일정 cron 식 (issue #2) — INTERFACE 2절 [[timers]]."""
import datetime as dt
import sqlite3
import tempfile
import os
import unittest

from taskforce import cron, manifest as mf
from taskforce.store import Store

from helpers import module, project


def ts(*a):
    return dt.datetime(*a).timestamp()


def at(t):
    return dt.datetime.fromtimestamp(t)


class CronExpr(unittest.TestCase):
    def test_weekly_monday_9(self):
        # 2026-10-28은 수요일 → 다음 월요일 11-02 09:00
        self.assertEqual(at(cron.next_after("0 9 * * MON", ts(2026, 10, 28, 12, 0))), dt.datetime(2026, 11, 2, 9, 0))

    def test_same_day_later(self):
        self.assertEqual(at(cron.next_after("30 9 * * *", ts(2026, 10, 28, 9, 0))), dt.datetime(2026, 10, 28, 9, 30))

    def test_strictly_after(self):
        self.assertEqual(at(cron.next_after("0 9 * * *", ts(2026, 10, 28, 9, 0))), dt.datetime(2026, 10, 29, 9, 0))

    def test_step_range_list(self):
        self.assertEqual(at(cron.next_after("*/15 * * * *", ts(2026, 10, 28, 9, 16))), dt.datetime(2026, 10, 28, 9, 30))
        self.assertEqual(at(cron.next_after("0 9-18/3 * * MON-FRI", ts(2026, 10, 30, 18, 1))), dt.datetime(2026, 11, 2, 9, 0))
        self.assertEqual(at(cron.next_after("0 0 1,15 * *", ts(2026, 10, 2))), dt.datetime(2026, 10, 15))

    def test_month_rollover_and_names(self):
        self.assertEqual(at(cron.next_after("0 0 1 JAN *", ts(2026, 10, 28))), dt.datetime(2027, 1, 1))
        self.assertEqual(at(cron.next_after("0 0 31 * *", ts(2026, 11, 1))), dt.datetime(2026, 12, 31))

    def test_sunday_0_and_7(self):
        a = cron.next_after("0 8 * * 0", ts(2026, 10, 28))
        self.assertEqual(a, cron.next_after("0 8 * * 7", ts(2026, 10, 28)))
        self.assertEqual(at(a), dt.datetime(2026, 11, 1, 8, 0))

    def test_dom_or_dow(self):
        # 일과 요일이 둘 다 제한되면 둘 중 하나만 맞아도 된다(표준 cron)
        self.assertEqual(at(cron.next_after("0 0 15 * MON", ts(2026, 10, 28))), dt.datetime(2026, 11, 2))

    def test_invalid(self):
        for bad in ("0 9 * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "0 9 * * FUNDAY", "5-1 * * * *"):
            with self.assertRaises(cron.CronError, msg=bad):
                cron.parse(bad)
        with self.assertRaisesRegex(cron.CronError, "5년"):
            cron.next_after("0 0 30 2 *", ts(2026, 1, 1))


class CronTimers(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()

    def test_manifest_accepts_cron(self):
        m = mf.load(module(self.dir, "LN", ["signal"], timers=[("learn", "cron:0 9 * * MON")])[1])
        self.assertEqual(m["timers"], [{"name": "learn", "cron": "0 9 * * MON"}])
        self.assertIn("learn", m["accepts"])

    def test_manifest_rejects_bad_or_both(self):
        with self.assertRaisesRegex(mf.ManifestError, "learn"):
            mf.load(module(self.dir, "LN", [], timers=[("learn", "cron:0 25 * * *")])[1])
        p = module(self.dir, "AU", [])[1]
        with open(p, "a") as f:
            f.write('\n[[timers]]\nname = "x"\nevery = "1d"\ncron = "0 9 * * *"\n')
        with self.assertRaisesRegex(mf.ManifestError, "하나만"):
            mf.load(p)

    def test_cron_timer_fires_and_reschedules(self):
        self.e.clock = lambda: ts(2026, 10, 28, 12, 0)
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "cron:0 9 * * MON")])[1])
        row = self.e.store.db.execute("SELECT * FROM timers").fetchone()
        self.assertEqual(at(row["next_at"]), dt.datetime(2026, 11, 2, 9, 0))
        self.e.clock = lambda: ts(2026, 11, 2, 9, 0, 30)
        self.e.tick_time(1)
        n = self.e.next("/LN")
        self.assertEqual((n["kind"], n["from_addr"]), ("learn", "@timer"))
        row = self.e.store.db.execute("SELECT * FROM timers").fetchone()
        self.assertEqual(at(row["next_at"]), dt.datetime(2026, 11, 9, 9, 0))

    def test_timers_lists_next_at(self):
        # issue #146 — 모듈이 타이머 갱신을 확인할 수 있게 엔진에 잡힌 타이머를 보여 준다
        self.e.clock = lambda: ts(2026, 10, 28, 12, 0)
        self.e.register(module(self.dir, "LN", ["signal"], timers=[("learn", "cron:0 9 * * MON")])[1])
        self.e.register(module(self.dir, "AU", [], timers=[("audit", "1h")])[1])
        rows = self.e.timers()
        self.assertEqual([(r["module"], r["name"]) for r in rows], [("/AU", "audit"), ("/LN", "learn")])
        self.assertEqual(rows[0]["every"], 3600)
        self.assertEqual((rows[1]["cron"], rows[1]["next_at"][:16]), ("0 9 * * MON", "2026-11-02T09:00"))
        self.assertEqual([r["name"] for r in self.e.timers("/LN")], ["learn"])

    def test_refresh_switches_every_to_cron(self):
        md, p = module(self.dir, "LN", ["signal"], timers=[("learn", "1d")])
        self.e.register(p)
        module(self.dir, "LN", ["signal"], timers=[("learn", "cron:0 9 * * *")])
        self.e.refresh("LN")
        m = self.e._mod("/LN")
        self.assertEqual(m["manifest"]["timers"][0].get("cron"), "0 9 * * *")
        self.assertEqual(self.e.store.db.execute("SELECT cron FROM timers").fetchone()["cron"], "0 9 * * *")


class RefreshAfterRun(unittest.TestCase):
    """issue: 모듈이 실행 중에 바꾼 timers는 실행이 끝나면 바로, 엔진이 켜질 때도 반영된다."""

    def setUp(self):
        from taskforce.runner import Runner
        self.dir, self.e = project()
        self.md, p = module(self.dir, "AU", ["audit-request"], timers=[("audit", "7d")])
        self.e.register(p)
        self.r = Runner(self.e, "unused")
        module(self.dir, "AU", ["audit-request"], timers=[("audit", "cron:0 7 * * 1")])  # 홈에서 바꿈

    def cron_of(self):
        return self.e.store.db.execute("SELECT cron FROM timers WHERE module='AU'").fetchone()["cron"]

    def test_after_run_end(self):
        self.assertIsNone(self.cron_of())
        self.r._end("R-000001", "AU", 0, None)
        self.assertEqual(self.cron_of(), "0 7 * * 1")

    def test_on_engine_start(self):
        self.r.recover()
        self.assertEqual(self.cron_of(), "0 7 * * 1")


class Migration(unittest.TestCase):
    def test_old_db_gets_cron_column(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "t.db")
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE timers (module TEXT NOT NULL, name TEXT NOT NULL, every REAL NOT NULL, "
                  "next_at REAL NOT NULL, PRIMARY KEY (module, name))")
        c.execute("INSERT INTO timers VALUES('LN','learn',86400,0)")
        c.commit(); c.close()
        s = Store(p)
        self.assertIsNone(s.db.execute("SELECT cron FROM timers").fetchone()["cron"])


if __name__ == "__main__":
    unittest.main()
