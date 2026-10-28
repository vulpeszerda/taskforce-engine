"""인스턴스 자가 업그레이드(issue #120) — DB 마이그레이션 체계, 새 버전 확인·다시 설치, 팩과 홈 차이, 사전 확인(gates)."""
import io
import json
import os
import sqlite3
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce import cli, store, upgrade
from taskforce.core import Engine, TFError
from taskforce.sdk import agent_module

from helpers import module, project

OLD, NEW = "a" * 40, "b" * 40


def events(e, type_):
    with open(e.events_path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if json.loads(x)["type"] == type_]


class Migrations(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.path = self.e.store.path
        self.backups = os.path.join(self.e.dir, "backups")

    def reopen_old(self, version=0):
        """버전 기록 전에 만든 DB처럼 user_version을 되돌린다."""
        self.e.store.db.conn.close()
        con = sqlite3.connect(self.path)
        con.execute(f"PRAGMA user_version={version}")
        con.commit()
        con.close()

    def test_new_db_is_latest_without_backup(self):
        self.assertEqual(self.e.store.version(), len(store.MIGRATIONS))
        self.assertFalse(os.path.isdir(self.backups) and os.listdir(self.backups))

    def test_unversioned_db_backs_up_and_migrates_once(self):
        self.reopen_old()
        e = Engine(self.dir)
        self.assertEqual(e.store.version(), len(store.MIGRATIONS))
        files = os.listdir(self.backups)
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0].startswith("pre-migrate-v0-"))
        self.assertEqual(events(e, "engine.migrated")[-1]["from"], 0)
        Engine(self.dir)  # 다시 열면 아무것도 하지 않는다
        self.assertEqual(len(os.listdir(self.backups)), 1)

    def test_failure_keeps_db_and_refuses_to_start(self):
        self.reopen_old(2)

        def broken(db):
            """깨진 마이그레이션"""
            db.execute("ALTER TABLE tickets ADD COLUMN x TEXT")
            raise sqlite3.OperationalError("일부러")

        with mock.patch.object(store, "MIGRATIONS", store.MIGRATIONS + (broken,)):
            with self.assertRaises(TFError) as cm:
                Engine(self.dir)
        self.assertIn("마이그레이션 4번(깨진 마이그레이션)", str(cm.exception))
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], 2)  # 하나도 반영되지 않았다
        self.assertNotIn("x", {r[1] for r in con.execute("PRAGMA table_info(tickets)")})
        con.close()
        self.assertTrue(os.listdir(self.backups))
        e = Engine(self.dir)  # 고친 엔진(원래 목록)으로는 뜬다
        self.assertEqual(len(events(e, "engine.migration_failed")), 1)

    def test_newer_db_is_not_opened(self):
        self.reopen_old(len(store.MIGRATIONS) + 1)
        with self.assertRaises(TFError) as cm:
            Engine(self.dir)
        self.assertIn("새 tf로", str(cm.exception))


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.inst = {"url": "ssh://git@github.com/o/r.git", "ref": "main", "commit": OLD}
        self.head = OLD
        self.reinstalled = []
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "고침 (#9)"}], "packs": {"DV": ["MODULE.md"]}}
        for name, fn in (("installed", lambda: dict(self.inst)), ("latest", lambda url, ref: self.head),
                         ("compare", lambda url, base, head: dict(cmp)),
                         ("reinstall", lambda url, ref: self.reinstalled.append((url, ref)))):
            p = mock.patch.object(upgrade, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def test_check_up_to_date(self):
        r = self.e.upgrade_check("/DV")
        self.assertEqual((r["new_version"], r["pending"], r["base"]), (False, False, OLD))

    def test_check_new_version_lists_commits_and_packs(self):
        self.head = NEW
        r = self.e.upgrade_check("/Leader")
        self.assertTrue(r["pending"] and r["new_version"])
        self.assertEqual(r["packs"], {"DV": ["MODULE.md"]})
        self.assertEqual(r["commits"][0]["title"], "고침 (#9)")

    def test_pack_changes_pending_even_if_already_installed(self):
        self.e.upgrade_check("/DV")  # base = OLD
        self.inst["commit"] = self.head = NEW  # 다른 길(tftf의 머지마다 다시 설치)로 이미 새 버전
        r = self.e.upgrade_check("/DV")
        self.assertEqual((r["new_version"], r["pending"]), (False, True))
        u = self.e.upgrade("/DV")
        self.assertEqual((u["reinstalled"], u["restart"], self.reinstalled), (False, None, []))
        self.assertFalse(self.e.upgrade_check("/DV")["pending"])  # 넘겼으니 다음엔 조용하다

    def test_upgrade_reinstalls_verifies_and_restarts(self):
        self.head = NEW
        self.e.upgrade_check("/DV")

        def reinstall(url, ref):
            self.reinstalled.append((url, ref))
            self.inst["commit"] = NEW
        with mock.patch.object(upgrade, "reinstall", reinstall):
            r = self.e.upgrade("/DV")
        self.assertEqual(self.reinstalled, [("ssh://git@github.com/o/r.git", "main")])
        self.assertTrue(r["reinstalled"])
        self.assertEqual(self.e.restart_request()["by"], "/DV")
        self.assertEqual((self.e.store.meta_get("upgrade:base"), self.e.store.meta_get("upgrade:previous")), (NEW, OLD))

    def test_mismatch_does_not_restart(self):
        self.head = NEW
        with self.assertRaises(TFError) as cm:
            self.e.upgrade("/DV")  # reinstall이 설치본을 바꾸지 않았다
        self.assertIn("재시작하지 않았어요", str(cm.exception))
        self.assertIsNone(self.e.restart_request())
        self.assertEqual(self.e.store.meta_get("upgrade:base"), OLD)
        self.assertEqual(len(events(self.e, "engine.upgrade_failed")), 1)

    def test_permissions(self):
        with self.assertRaises(TFError):
            self.e.upgrade_check("/AU")
        with self.assertRaises(TFError):
            self.e.upgrade("/Leader")

    def test_not_git_install(self):
        with mock.patch.object(upgrade, "installed", lambda: None):
            with self.assertRaises(TFError):
                self.e.upgrade_check("@outer")


class PackFiles(unittest.TestCase):
    def test_charter_pack_lists_files_differing_from_home(self):
        d, e = project()
        e.install("DV")
        self.assertEqual(e.charter(pack="DV")["files"], [])
        with open(os.path.join(e.home("DV"), "MODULE.md"), "a") as f:
            f.write("\n홈에서 고침\n")
        os.remove(os.path.join(e.home("DV"), "agent.toml"))
        self.assertEqual(e.charter(pack="DV")["files"], ["MODULE.md", "agent.toml"])

    def test_dv_pack_has_daily_check_gate(self):
        import tomllib
        pack = Engine.pack_path("DV")
        with open(os.path.join(pack, "module.toml"), "rb") as f:
            self.assertIn("upgrade-check", [t["name"] for t in tomllib.load(f)["timers"]])
        with open(os.path.join(pack, "agent.toml"), "rb") as f:
            self.assertEqual(tomllib.load(f)["gates"]["upgrade-check"], ["tf", "engine-upgrade", "--check"])


class FakeClient:
    calls = []
    ticket = None
    result = None

    def call(self, op, **kw):
        FakeClient.calls.append((op, kw))
        return FakeClient.ticket if op == "claim" else FakeClient.result


class Gates(unittest.TestCase):
    def setUp(self):
        _, e = project()
        md, _ = module(e.project, "M", ["upgrade-check"])
        self.md = md
        FakeClient.calls = []
        FakeClient.ticket = {"id": "M-1", "kind": "upgrade-check", "title": "정기 일정", "data": {}}

    def run_main(self, gate_code):
        with open(os.path.join(self.md, "agent.toml"), "w") as f:
            f.write(f'[gates]\nupgrade-check = [{json.dumps(sys.executable)}, "-c", '
                    f'"print(\'확인 결과\'); raise SystemExit({gate_code})"]\n')
        seen = []

        class Stop(Exception):
            pass

        def agent(prompt, **kw):
            seen.append(prompt)
            raise Stop
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": self.md}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent), redirect_stdout(io.StringIO()):
            try:
                agent_module.main()
            except Stop:
                pass
        return seen

    def test_nothing_to_do_skips_agent(self):
        self.assertEqual(self.run_main(0), [])
        op, kw = FakeClient.calls[-1]
        self.assertEqual((op, kw["id"]), ("done", "M-1"))
        self.assertIn("확인 결과", kw["result"])

    def test_something_to_do_passes_output_to_agent(self):
        seen = self.run_main(3)
        self.assertEqual(len(seen), 1)
        self.assertIn('"exit_code": 3', seen[0])
        self.assertIn("확인 결과", seen[0])


class CLI(unittest.TestCase):
    def test_tf_engine_upgrade_check_exit_code(self):
        for pending, code in ((True, cli.UPGRADE_PENDING), (False, 0)):
            FakeClient.calls = []
            FakeClient.result = {"pending": pending}
            with mock.patch.object(cli, "Client", FakeClient), redirect_stdout(io.StringIO()):
                self.assertEqual(cli.tf_main(["engine-upgrade", "--check"]), code)
            self.assertEqual(FakeClient.calls, [("engine_upgrade", {"check": True})])


if __name__ == "__main__":
    unittest.main()
