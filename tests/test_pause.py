"""모듈 멈추기·다시 켜기(issue #27) — 누가 할 수 있는지, 관찰 기록, 디렉터리 표시, 디스패치."""
import json
import unittest

from taskforce.core import TFError
from taskforce.runner import Runner

from helpers import module, project


class Pause(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("EW", ["ops"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def events(self, prefix):
        return self.e.observe("@outer", type_prefix=prefix)

    def test_only_human_or_leader(self):
        with self.assertRaisesRegex(TFError, "Leader만"):
            self.e.pause("/EW", "EW")
        self.e.pause("/Leader", "EW", "점검")
        with self.assertRaisesRegex(TFError, "Leader만"):
            self.e.resume("/EW", "EW")
        self.e.resume("@outer", "EW")

    def test_unknown_and_double(self):
        with self.assertRaisesRegex(TFError, "없어요"):
            self.e.pause("@outer", "Nope")
        with self.assertRaisesRegex(TFError, "멈춰 있지 않아요"):
            self.e.resume("@outer", "EW")
        self.e.pause("@outer", "EW")
        with self.assertRaisesRegex(TFError, "이미 멈춰"):
            self.e.pause("@outer", "EW")

    def test_events_record_who_and_why(self):
        self.e.pause("@outer", "EW", "폴더 이사")
        self.e.resume("/Leader", "EW")
        p, r = self.events("module.paused")[-1], self.events("module.resumed")[-1]
        self.assertEqual((p["module"], p["by"], p["reason"]), ("EW", "@outer", "폴더 이사"))
        self.assertEqual((r["module"], r["by"]), ("EW", "/Leader"))

    def test_directory_shows_paused(self):
        self.e.pause("@outer", "EW", "폴더 이사")
        d = {m["address"]: m for m in self.e.directory()}
        self.assertTrue(d["/EW"]["paused"])
        self.assertEqual((d["/EW"]["paused_by"], d["/EW"]["paused_reason"]), ("@outer", "폴더 이사"))
        self.assertFalse(d["/Leader"]["paused"])
        self.e.resume("@outer", "EW")
        self.assertFalse({m["address"]: m for m in self.e.directory()}["/EW"]["paused"])

    def test_dispatch_skips_paused_and_tickets_wait(self):
        r = Runner(self.e, "unix:/nonexistent")
        started = []
        r.start = started.append
        t = self.e.send("/Leader", "/EW", "ops", {"action": "x"}, _trusted=True)
        self.e.pause("@outer", "EW")
        r.dispatch()
        self.assertNotIn("EW", started)
        self.assertEqual(self.e.store.ticket(t)["status"], "todo")  # 멈춘 동안 티켓은 쌓인다
        self.e.resume("@outer", "EW")
        r.dispatch()
        self.assertIn("EW", started)

    def test_reregister_resumes_with_record(self):
        self.e.pause("@outer", "EW")
        self.e.register(module(self.dir, "EW", ["ops"])[1])
        self.assertIsNone(self.e.paused("EW"))
        self.assertEqual(self.events("module.resumed")[-1]["by"], "@engine")

    def test_engine_pause_uses_same_format(self):
        self.e.set_paused("EW", "@engine", "연속 2회 실패")
        self.assertEqual(self.e.paused("EW")["by"], "@engine")
        self.assertEqual(self.events("module.paused")[-1]["by"], "@engine")
        self.assertTrue(self.e.store.meta_get("paused:EW", False))  # 옛 키도 그대로

    def test_cli(self):
        from taskforce.cli import engine_main
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(engine_main(["pause", self.dir, "EW", "--reason", "점검"]), 0)
        self.assertTrue(json.loads(out.getvalue())["paused"])
        self.assertTrue(self.e.paused("EW"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(engine_main(["resume", self.dir, "EW"]), 0)
        self.assertIsNone(self.e.paused("EW"))


if __name__ == "__main__":
    unittest.main()
