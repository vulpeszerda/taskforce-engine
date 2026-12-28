"""인스턴스 자가 업그레이드(issue #120) — DB 마이그레이션 체계, 새 버전 확인·다시 설치, 팩과 홈 차이, 사전 확인(gates)."""
import io
import json
import os
import shutil
import sqlite3
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce import cli, cron, store, upgrade
from taskforce.core import Engine, TFError
from taskforce.sdk import agent_module

from helpers import module, project

OLD, NEW = "a" * 40, "b" * 40


def events(e, type_):
    if not os.path.exists(e.events_path):
        return []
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
        self.assertIn(f"마이그레이션 {len(store.MIGRATIONS) + 1}번(깨진 마이그레이션)", str(cm.exception))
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

    def test_base_only_upgrade_asks_about_changed_settings(self):  # issue #314 — 다시 설치 없이 base만 옮길 때도
        self.e.install("Leader")
        self.e.install("DV")
        with open(os.path.join(self.e.store.module("DV")["root"], "agent.toml"), "a", encoding="utf-8") as f:
            f.write("\n# 홈만 고침\n")  # 홈 ≠ 새 팩 — 묻는다
        self.e.upgrade_check("/DV")
        self.inst["commit"] = self.head = NEW
        cmp = {"commits": [], "packs": {"DV": ["agent.toml", "MODULE.md"], "Leader": ["MODULE.md"]}, "migrations": [],
               "settings": {"DV": [{"file": "agent.toml", "patch": "+" + "x" * 5000}, {"file": "MODULE.md", "patch": "+y"}],
                            "Leader": [{"file": "MODULE.md", "patch": "+z"}]}}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            u = self.e.upgrade("/DV")
        self.assertEqual(len(u["settings_tickets"]), 1)  # 홈이 이미 새 팩과 같은 파일·모듈은 묻지 않는다(issue #368)
        t = self.e.store.ticket(u["settings_tickets"][0])
        self.assertEqual((t["to_addr"], json.loads(t["data"])["kind"]), ("/Leader", "pack_settings"))
        self.assertEqual(json.loads(t["data"])["files"], ["agent.toml"])
        self.assertIn("… (줄임)", t["body"])
        self.assertNotIn("## 홈의 `.git`", t["body"])

    def test_pack_file_ticket_tells_human_to_remove_home_git(self):  # issue #410 — 옛 ST 팩이 만든 홈의 .git
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        os.makedirs(os.path.join(root, ".git"))
        with open(os.path.join(root, "MODULE.md"), "a", encoding="utf-8") as f:
            f.write("\n홈이 고침\n")  # 홈 ≠ 새 팩 — 묻는다
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "MODULE.md", "patch": "+a"}]})
        body = self.e.store.ticket(sent[0])["body"]
        self.assertIn("사람이 보관한 뒤 지워야", body)
        self.assertIn(f"rm -rf {root}/.git", body)

    def test_pack_file_ticket_skips_files_sync_will_copy(self):  # issue #368 — 홈 = 지난번 본 팩이면 다음 시작 때 복사된다
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        for name, text in (("MODULE.md", "옛 팩 그대로\n"), ("RULES.md", "홈이 고침\n")):
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write(text)
        with self.e.store.tx():
            self.e.store.meta_set("pack_files:DV", {"MODULE.md": self.e._file_hash(os.path.join(root, "MODULE.md")),
                                                    "RULES.md": "옛 해시"})
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "MODULE.md", "patch": "+a"},
                                                               {"file": "RULES.md", "patch": "+b"},
                                                               {"file": "skills/new/SKILL.md", "patch": "+c"}]})  # 새 파일도 sync가 복사(issue #376)
        self.assertEqual(len(sent), 1)
        t = self.e.store.ticket(sent[0])
        self.assertEqual(json.loads(t["data"])["files"], ["RULES.md"])
        self.assertIn("/DV 코어 팩 파일(RULES.md)", t["title"])

    def test_pack_file_ticket_skips_file_missing_in_home(self):  # issue #416 — 홈이 `{packs}/…`로 팩 것을 바로 씀
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        with open(os.path.join(root, "RULES.md"), "a", encoding="utf-8") as f:
            f.write("\n홈이 고침\n")
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "tools/gate.py", "patch": "+a", "base": "옛\n"},
                                                               {"file": "RULES.md", "patch": "+b"}]})
        self.assertEqual(json.loads(self.e.store.ticket(sent[0])["data"])["files"], ["RULES.md"])
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "tools/gate.py", "patch": "+a", "base": "옛\n"}]})
        self.assertEqual(sent, [])  # 홈에 없는 파일만 바뀜 — 알림 없음

    def test_pack_file_ticket_sent_once_per_upgrade(self):  # issue #437 — base만 옮김과 upgrade_started가 같은 구간을 다 넘김
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        with open(os.path.join(root, "RULES.md"), "a", encoding="utf-8") as f:
            f.write("\n홈이 고침\n")
        files = {"DV": [{"file": "RULES.md", "patch": "+b"}]}
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, files)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.e._pack_settings_tickets(OLD, NEW, files)[0], [])  # 같은 알림 두 번째 — 건너뜀
        self.assertEqual(len(self.e._pack_settings_tickets(NEW, "c" * 40, files)[0]), 1)  # 다음 업그레이드는 다시 묻는다

    def test_pack_file_ticket_skips_change_already_in_home(self):  # issue #399 — 옛 팩·홈·새 팩 3방향 비교
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        with open(os.path.join(self.e.PACKS_DIR, "DV", "agent.toml"), encoding="utf-8") as f:
            new = f.read()
        with open(os.path.join(self.e.PACKS_DIR, "DV", "MODULE.md"), encoding="utf-8") as f:
            new_md = f.read()
        with open(os.path.join(root, "agent.toml"), "w", encoding="utf-8") as f:
            f.write("# 홈만 고친 줄\n\n" + new)  # 팩 변경(마지막 줄)이 들어 있고 홈만 다른 줄도 있다
        with open(os.path.join(root, "MODULE.md"), "w", encoding="utf-8") as f:
            f.write(new_md + "\n홈만 다른 끝 줄\n")
        old = new.rstrip("\n").rsplit("\n", 1)[0] + "\n"  # 옛 팩 = 새 팩에서 마지막 줄을 뺀 것
        old_md = new_md + "\n팩이 지운 끝 줄\n"  # 홈이 같은 자리를 다르게 — 충돌이라 묻는다
        sent, applied = self.e._pack_settings_tickets(OLD, NEW, {"DV": [
            {"file": "agent.toml", "patch": "+a", "base": old}, {"file": "MODULE.md", "patch": "+b", "base": old_md}]})
        self.assertEqual(applied, {"DV": ["agent.toml"]})
        self.assertEqual(json.loads(self.e.store.ticket(sent[0])["data"])["files"], ["MODULE.md"])
        sent, applied = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "agent.toml", "patch": "+a", "base": old}]})
        self.assertEqual((sent, applied), ([], {"DV": ["agent.toml"]}))  # 모두 이미 반영 — 알림 없음
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "agent.toml", "patch": "+a", "base": None}]})
        self.assertEqual(len(sent), 1)  # 옛 팩을 못 읽었으면 지금처럼 묻는다

    def test_pack_file_ticket_merges_non_overlapping_change(self):  # issue #425 — 겹치지 않으면 병합해 홈에 쓴다
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        texts, base = {}, {}
        for name in ("MODULE.md", "agent.toml"):
            with open(os.path.join(self.e.PACKS_DIR, "DV", name), encoding="utf-8") as f:
                texts[name] = f.read()
            base[name] = texts[name].rstrip("\n").rsplit("\n", 1)[0] + "\n"  # 옛 팩 = 새 팩에서 마지막 줄을 뺀 것
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write("# 홈만 고친 첫 줄\n\n" + base[name])  # 홈 = 옛 팩 + 팩 변경과 떨어진 홈만의 줄
        home_toml = self.e._read_text(os.path.join(root, "agent.toml"))
        sent, applied = self.e._pack_settings_tickets(OLD, NEW, {"DV": [
            {"file": "MODULE.md", "patch": "+a", "base": base["MODULE.md"]},
            {"file": "agent.toml", "patch": "+b", "base": base["agent.toml"]}]})
        self.assertEqual(applied, {"DV": ["MODULE.md"]})
        merged = self.e._read_text(os.path.join(root, "MODULE.md"))
        self.assertTrue(merged.startswith("# 홈만 고친 첫 줄\n"))  # 홈만의 줄은 남고
        self.assertIn(texts["MODULE.md"].rstrip("\n").rsplit("\n", 1)[1], merged)  # 팩 변경이 들어간다
        self.assertEqual(json.loads(self.e.store.ticket(sent[0])["data"])["files"], ["agent.toml"])  # 설정은 묻기만
        self.assertEqual(self.e._read_text(os.path.join(root, "agent.toml")), home_toml)
        ev = self.e.observe("@outer", type_prefix="module.pack_files_updated")[-1]
        self.assertEqual((ev["module"], ev["files"], ev["merged"]), ("DV", ["MODULE.md"], True))

    def test_pack_file_ticket_closed_at_claim_if_home_caught_up(self):  # issue #406 — 실행 직전에 다시 본다
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        for name in ("agent.toml", "module.toml"):
            with open(os.path.join(root, name), "a", encoding="utf-8") as f:
                f.write("\n# 홈만 고침\n")
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "agent.toml", "patch": "+a"}]})
        sent2, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "module.toml", "patch": "+b"}]})
        # 이행 티켓이 먼저 홈을 고쳐 둠 — agent.toml만 새 팩과 같아짐
        shutil.copy(os.path.join(self.e.PACKS_DIR, "DV", "agent.toml"), os.path.join(root, "agent.toml"))
        t = self.e.claim("/Leader")
        self.assertEqual(t["id"], sent2[0])  # 아직 다른 것은 Leader가 받는다
        closed = self.e.store.ticket(sent[0])
        self.assertEqual(closed["status"], "done")
        self.assertIn("agent.toml", closed["result"])

    def test_pack_file_ticket_wakes_only_for_settings_or_contract(self):  # issue #554
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        os.makedirs(os.path.join(root, "schemas"), exist_ok=True)
        for name in ("agent.toml", "module.toml", "MODULE.md", "RULES.md", "schemas/build.json"):
            with open(os.path.join(root, name), "a", encoding="utf-8") as f:
                f.write("\n# 홈만 고침\n")
        for files, fyi in ((["MODULE.md", "RULES.md"], 1), (["MODULE.md", "agent.toml"], 0), (["module.toml"], 0),
                           (["MODULE.md", "schemas/build.json"], 0)):
            sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": f, "patch": "+a"} for f in files]})
            t = self.e.store.ticket(sent[0])
            self.assertEqual((json.loads(t["data"])["files"], t["fyi"]), (files, fyi))

    def test_pack_file_fyi_closed_at_claim_fyi_if_home_caught_up(self):  # issue #554 — 알림으로 가도 #406 확인을 거친다
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        for name in ("MODULE.md", "RULES.md"):
            with open(os.path.join(root, name), "a", encoding="utf-8") as f:
                f.write("\n홈만 고침\n")
        sent, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "MODULE.md", "patch": "+a"}]})
        sent2, _ = self.e._pack_settings_tickets(OLD, NEW, {"DV": [{"file": "RULES.md", "patch": "+b"}]})
        self.assertIsNone(self.e.claim("/Leader"))  # 알림만으로는 깨우지 않는다
        shutil.copy(os.path.join(self.e.PACKS_DIR, "DV", "MODULE.md"), os.path.join(root, "MODULE.md"))
        self.assertEqual([t["id"] for t in self.e.claim_fyi("/Leader")], sent2)  # 아직 다른 것만 넘긴다
        closed = self.e.store.ticket(sent[0])
        self.assertEqual(closed["status"], "done")
        self.assertIn("MODULE.md", closed["result"])

    def test_already_applied_three_way(self):  # issue #399
        self.assertTrue(upgrade.already_applied("h\na\nB\n", "a\nb\n", "a\nB\n"))
        self.assertFalse(upgrade.already_applied("h\na\nb\n", "a\nb\n", "a\nB\n"))  # 아직 안 들어감
        self.assertFalse(upgrade.already_applied("a\nC\n", "a\nb\n", "a\nB\n"))  # 충돌
        self.assertFalse(upgrade.already_applied(None, "a\n", "b\n"))
        self.assertEqual(upgrade.merge3("h\na\nb\n", "a\nb\n", "a\nB\n"), "h\na\nB\n")  # issue #425
        self.assertIsNone(upgrade.merge3("a\nC\n", "a\nb\n", "a\nB\n"))  # 충돌

    def test_already_applied_whitespace_only_conflict(self):  # issue #490
        base = "t\n\nold line\nx\n"
        new = "t\n\nnew words here\nx\n"
        home = "t\n\nnew words\nhere\nx\n"  # 같은 글을 줄만 다르게 접음 → 충돌하지만 반영됨
        self.assertIsNone(upgrade.merge3(home, base, new))
        self.assertTrue(upgrade.already_applied(home, base, new))
        self.assertFalse(upgrade.already_applied("t\n\nnew word here\nx\n", base, new))  # 글자가 다름
        # 충돌 밖 다른 팩 변경이 홈에 없으면 아직 안 들어감
        self.assertFalse(upgrade.already_applied(home, base + "\n\n\n\nend\n", new + "\n\n\n\nEND\n"))
        self.assertTrue(upgrade.already_applied(home + "\n\n\n\nEND\n", base + "\n\n\n\nend\n", new + "\n\n\n\nEND\n"))

    def test_upgrade_reinstalls_verifies_and_restarts(self):
        self.head = NEW
        self.e.upgrade_check("/DV")

        def reinstall(url, ref):
            self.reinstalled.append((url, ref))
            self.inst["commit"] = NEW
        with mock.patch.object(upgrade, "reinstall", reinstall):
            r = self.e.upgrade("/DV")
        self.assertEqual(self.reinstalled, [("ssh://git@github.com/o/r.git", NEW)])  # 브랜치가 아니라 확인한 커밋(issue #162)
        self.assertTrue(r["reinstalled"])
        self.assertEqual(self.e.restart_request()["by"], "/DV")
        self.assertEqual((self.e.store.meta_get("upgrade:base"), self.e.store.meta_get("upgrade:previous")), (NEW, OLD))
        self.assertEqual(self.e._upgrade_marker()["to"], NEW)  # 재시작 직전 시험(upgrade_switch)이 이어받는다
        self.assertFalse(events(self.e, "engine.upgraded"))  # 새 버전이 뜬 뒤에 남긴다

    def test_mismatch_does_not_restart(self):
        self.head = NEW
        with self.assertRaises(TFError) as cm:
            self.e.upgrade("/DV")  # reinstall이 설치본을 바꾸지 않았다
        self.assertIn("재시작하지 않았어요", str(cm.exception))
        self.assertIsNone(self.e.restart_request())
        self.assertEqual(self.e.store.meta_get("upgrade:base"), OLD)
        self.assertEqual(len(events(self.e, "engine.upgrade_failed")), 1)
        self.assertEqual(self.reinstalled[-1], ("ssh://git@github.com/o/r.git", OLD))  # 이전 커밋으로 다시 설치(issue #122)
        self.assertIsNone(self.e._upgrade_marker())

    def test_reinstall_failure_rolls_back_and_reports_incident(self):
        self.e.install("Leader")
        self.head = NEW

        def reinstall(url, ref):
            self.reinstalled.append(ref)
            if ref == NEW:
                self.inst["commit"] = "c" * 40  # 반쯤 설치되고 실패
                raise upgrade.UpgradeError("pip 실패")
            self.inst["commit"] = ref
        with mock.patch.object(upgrade, "reinstall", reinstall):
            with self.assertRaises(TFError):
                self.e.upgrade("/DV")
        self.assertEqual((self.reinstalled, self.inst["commit"]), ([NEW, OLD], OLD))
        ev = events(self.e, "engine.upgrade_failed")[-1]
        self.assertTrue(ev["rolled_back"])
        self.assertIn("pip 실패", ev["reason"])
        inc = self.e.store.db.execute("SELECT title FROM tickets WHERE kind='incident' AND to_addr='/Leader'").fetchall()
        self.assertEqual(len(inc), 1)
        self.assertIn("되돌렸다", inc[0]["title"])

    def test_same_install_failure_reports_once_until_worse_or_success(self):  # issue #278
        self.e.install("Leader")
        self.head = NEW
        rollback_ok = [True]

        def reinstall(url, ref):
            if ref != OLD:
                raise upgrade.UpgradeError("ssh 거절")
            if not rollback_ok[0]:
                raise upgrade.UpgradeError("되돌리기도 거절")
            self.inst["commit"] = ref

        def fail():
            with mock.patch.object(upgrade, "reinstall", reinstall):
                with self.assertRaises(TFError):
                    self.e.upgrade("/DV")

        def titles():
            return [r["title"] for r in self.e.store.db.execute(
                "SELECT title FROM tickets WHERE kind='incident' AND to_addr='/Leader' ORDER BY id")]
        fail()
        fail()  # 같은 from→to 재시도 — 알리지 않는다
        self.assertEqual(len(titles()), 1)
        self.assertEqual([ev["notified"] for ev in events(self.e, "engine.upgrade_failed")], [True, False])
        rollback_ok[0] = False
        fail()  # 되돌리기까지 실패 — 나빠졌으니 다시
        self.assertEqual(len(titles()), 2)
        self.assertIn("되돌리지 못함", titles()[-1])
        rollback_ok[0] = True
        self.inst["commit"] = OLD
        fail()  # 되돌리기가 다시 되어도 나아진 것이니 알리지 않는다
        self.assertEqual(len(titles()), 2)
        self.head = "c" * 40
        fail()  # 다른 to — 새 사건
        self.assertEqual(len(titles()), 3)
        self.e._upgrade_marker({"from": OLD, "to": NEW, "by": "/DV", "commits": [], "packs": {}, "migrations": []})
        self.e.upgrade_started()  # 새 버전이 떴다 — 기록을 지운다
        self.assertIsNone(self.e.store.meta_get("upgrade:install_failed"))

    def test_main_moving_during_install_still_installs_checked_commit(self):  # issue #162 결함 1
        self.head = NEW

        def reinstall(url, ref):  # 확인 뒤 main이 한 번 더 움직였다 — 브랜치 이름이면 그 커밋을 받는다
            self.head = "c" * 40
            self.inst["commit"] = self.inst["ref"] = ref if ref != "main" else self.head
        with mock.patch.object(upgrade, "reinstall", reinstall):
            r = self.e.upgrade("/DV")
        self.assertEqual((r["to"], self.inst["commit"]), (NEW, NEW))
        self.assertTrue(r["reinstalled"])

    def test_after_rollback_check_follows_remembered_branch(self):  # issue #162 결함 2
        asked = []
        self.e.upgrade_check("/DV")  # main으로 설치된 동안 따라갈 곳을 기억한다
        self.inst["ref"] = OLD  # 되돌리기가 커밋으로 다시 설치했다
        with mock.patch.object(upgrade, "latest", lambda url, ref: asked.append(ref) or NEW):
            r = self.e.upgrade_check("/DV")
        self.assertEqual((asked, r["ref"], r["latest"]), (["main"], "main", NEW))

    def test_commit_install_without_remembered_branch_follows_head(self):  # issue #162 — 고치기 전에 되돌린 인스턴스
        asked = []
        self.inst["ref"] = OLD
        with mock.patch.object(upgrade, "latest", lambda url, ref: asked.append(ref) or NEW):
            self.e.upgrade_check("/DV")
        self.assertEqual(asked, ["HEAD"])
        self.assertIsNone(self.e.store.meta_get("upgrade:ref"))

    def test_permissions(self):
        with self.assertRaises(TFError):
            self.e.upgrade_check("/AU")
        with self.assertRaises(TFError):
            self.e.upgrade("/Leader")

    def test_not_git_install(self):
        with mock.patch.object(upgrade, "installed", lambda: None):
            with self.assertRaises(TFError):
                self.e.upgrade_check("@outer")


class RemoteRetry(unittest.TestCase):  # issue #276 — GitHub SSH 인증이 가끔 거절된다
    def run_with(self, codes):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            code = codes[len(calls) - 1]
            return mock.Mock(returncode=code, stdout=f"{NEW}\trefs/heads/main\n" if not code else "",
                             stderr="Permission denied (publickey)")
        with mock.patch.object(upgrade.subprocess, "run", fake), mock.patch.object(upgrade, "RETRY_WAIT", 0):
            try:
                return upgrade.latest("ssh://git@github.com/o/r.git", "main"), len(calls)
            except upgrade.UpgradeError as ex:
                return str(ex), len(calls)

    def test_transient_failure_retried(self):
        self.assertEqual(self.run_with([128, 128, 0]), (NEW, 3))

    def test_gives_up_after_three(self):
        msg, n = self.run_with([128, 128, 128])
        self.assertEqual(n, 3)
        self.assertIn("Permission denied", msg)

    def test_timeout_not_retried(self):
        calls = []

        def slow(cmd, **kw):
            calls.append(cmd)
            raise upgrade.subprocess.TimeoutExpired(cmd, 60)
        with mock.patch.object(upgrade.subprocess, "run", slow), self.assertRaises(upgrade.UpgradeError):
            upgrade.latest("ssh://git@github.com/o/r.git", "main")
        self.assertEqual(len(calls), 1)


class ReinstallAgentport(unittest.TestCase):  # issue #442 — tf는 --no-deps라 필수 의존 agentport를 따로 깐다
    def run_with(self, agentport_code):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            code = agentport_code if upgrade.AGENTPORT in cmd else 0
            return mock.Mock(returncode=code, stdout="", stderr="Permission denied (publickey)")
        err = io.StringIO()
        with mock.patch.object(upgrade.subprocess, "run", fake), mock.patch.object(upgrade, "RETRY_WAIT", 0), \
                mock.patch.object(sys, "stderr", err):
            upgrade.reinstall("ssh://git@github.com/o/r.git", NEW)
        return calls, err.getvalue()

    def test_installs_agentport_after_tf(self):
        calls, err = self.run_with(0)
        self.assertEqual(len(calls), 2)
        self.assertIn("--no-deps", calls[0])
        self.assertIn(upgrade.AGENTPORT, calls[1])
        self.assertEqual(err, "")

    def test_agentport_failure_only_warns(self):
        calls, err = self.run_with(128)
        self.assertEqual(len(calls), 4)  # tf 한 번 + agentport 세 번 시도
        self.assertIn("agentport", err)


class AutoUpgrade(unittest.TestCase):
    """issue #122 — [upgrade] cron 주기 확인, 재시작 직전 시험(upgrade_switch)과 되돌리기, 다시 뜬 뒤 기록."""
    setUp = Upgrade.setUp

    def bump(self, url, ref):  # pip처럼 커밋으로 설치하면 requested_revision도 그 커밋이 된다
        self.reinstalled.append(ref)
        self.inst["commit"] = self.inst["ref"] = ref

    def tick(self, due_passed=True):
        self.e.upgrade_tick(1_000_000)  # 처음 — 다음 시각만 정한다
        if due_passed:
            self.e.upgrade_tick(1_000_000 + 86400)
        if self.e._upgrading:
            self.e._upgrading.join(5)

    def test_off_unless_run(self):
        self.head = NEW
        self.tick()
        self.assertIsNone(self.e.store.meta_get("upgrade:next_at"))

    def test_first_tick_only_schedules(self):
        self.e.auto_upgrade = True
        self.head = NEW
        self.tick(due_passed=False)
        self.assertGreater(self.e.store.meta_get("upgrade:next_at"), 1_000_000)
        self.assertEqual(self.reinstalled, [])

    def test_default_cron_is_five_minutes(self):  # issue #130
        self.assertEqual(self.e.cfg["upgrade_cron"], "*/5 * * * *")

    def test_later_saved_time_rescheduled_to_current_cron(self):  # issue #130 — 옛 주기로 잡은 시각을 기다리지 않는다
        self.e.auto_upgrade = True
        now = 1_000_000
        with self.e.store.tx():
            self.e.store.meta_set("upgrade:next_at", now + 12 * 3600)
        self.e.upgrade_tick(now)
        self.assertEqual(self.e.store.meta_get("upgrade:next_at"), cron.next_after("*/5 * * * *", now))
        self.assertLessEqual(self.e.store.meta_get("upgrade:next_at"), now + 300)
        self.assertIsNone(self.e._upgrading)

    def test_cron_due_upgrades_and_keeps_pack_base(self):
        self.e.auto_upgrade = True
        self.head = NEW
        with mock.patch.object(upgrade, "reinstall", self.bump):
            self.tick()
        self.assertEqual(self.reinstalled, [NEW])
        self.assertEqual(self.e.restart_request()["by"], "@engine")
        self.assertEqual(self.e.store.meta_get("upgrade:base"), OLD)  # 팩 변경은 DV upgrade-check가 계속 알린다

    def test_cron_due_nothing_new(self):
        self.e.auto_upgrade = True
        self.tick()
        self.assertEqual((self.reinstalled, self.e.restart_request()), ([], None))
        self.assertFalse(events(self.e, "engine.upgraded"))

    def incidents(self):
        return self.e.store.db.execute("SELECT title, body FROM tickets WHERE kind='incident' AND to_addr='/Leader'"
                                       ).fetchall()

    def test_repeated_check_failure_sends_one_incident_until_success(self):  # issue #170
        self.e.install("Leader")

        def broken(url, ref):
            raise upgrade.UpgradeError("커밋이 없어요")
        with mock.patch.object(upgrade, "latest", broken):
            for _ in range(Engine.UPGRADE_ALERT_AFTER - 1):
                self.e._auto_upgrade()
            self.assertEqual(self.incidents(), [])
            for _ in range(5):
                self.e._auto_upgrade()
        inc = self.incidents()
        self.assertEqual(len(inc), 1)
        self.assertIn(f"{Engine.UPGRADE_ALERT_AFTER}회 연속", inc[0]["title"])
        self.assertIn("커밋이 없어요", inc[0]["body"])
        self.e._auto_upgrade()  # 성공하면 0으로
        self.assertIsNone(self.e.store.meta_get("upgrade:failing"))
        with mock.patch.object(upgrade, "latest", broken):
            for _ in range(Engine.UPGRADE_ALERT_AFTER):
                self.e._auto_upgrade()
        self.assertEqual(len(self.incidents()), 2)

    def test_install_failure_incident_counts_as_told(self):  # issue #170 — 설치 실패는 이미 알렸다
        self.e.install("Leader")
        self.head = NEW  # reinstall이 설치본을 바꾸지 않아 매번 설치 실패
        for _ in range(Engine.UPGRADE_ALERT_AFTER):
            self.e._auto_upgrade()
        self.assertFalse(any("연속" in r["title"] for r in self.incidents()))
        self.assertEqual(self.e.store.meta_get("upgrade:failing")["count"], Engine.UPGRADE_ALERT_AFTER)

    def test_bad_cron_rejected(self):
        with open(os.path.join(self.e.dir, "config.toml"), "a") as f:
            f.write('\n[upgrade]\ncron = "매일"\n')
        with self.assertRaises(TFError):
            Engine(self.dir)

    def prepare_switch(self):
        self.head = NEW
        with mock.patch.object(upgrade, "reinstall", self.bump):
            self.e.upgrade("@engine", auto=True)

    def test_switch_ok_then_started_records_upgraded(self):
        self.prepare_switch()
        with mock.patch.object(upgrade, "verify", lambda project: None):
            r = self.e.upgrade_switch()
        self.assertTrue(r["ok"] and os.path.exists(r["backup"]))
        self.assertTrue(os.path.basename(r["backup"]).startswith("pre-upgrade-"))
        self.assertIsNone(self.e.upgrade_switch())  # 시험을 통과했으면 다시 하지 않는다
        e2 = Engine(self.dir)  # 새 버전으로 다시 뜸
        e2.upgrade_started()
        ev = events(e2, "engine.upgraded")[-1]
        self.assertEqual((ev["installed"], ev["latest"], ev["reinstalled"]), (OLD, NEW, True))
        self.assertIsNone(e2._upgrade_marker())

    def upgraded_tickets(self, e):
        return [r for r in e.store.db.execute("SELECT title, body, data FROM tickets WHERE kind='incident' "
                                              "AND to_addr='/Leader'").fetchall()
                if json.loads(r["data"]).get("kind") == "upgraded"]

    def test_started_sends_leader_changes_and_migrations(self):  # issue #209
        self.e.install("Leader")
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "필수 칸 (#185)"}], "packs": {"DV": ["MODULE.md"]},
               "migrations": ["#185: 받는 종류에 required를 적고 update_contract"]}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        with mock.patch.object(upgrade, "verify", lambda project: None):
            self.e.upgrade_switch()
        e2 = Engine(self.dir)
        e2.upgrade_started()
        t = self.upgraded_tickets(e2)
        self.assertEqual(len(t), 1)
        self.assertIn("tf 업그레이드(커밋 1개)", t[0]["title"])
        self.assertNotIn(OLD[:7], t[0]["title"])  # 해시는 `## 확인`에만(issue #334)
        for s in ("#185: 받는 종류에 required", "/DV: MODULE.md", "`bbbbbbb` 필수 칸 (#185)"):
            self.assertIn(s, t[0]["body"])
        self.assertEqual(e2.store.meta_get("upgrade:base"), NEW)  # 팩 변경을 넘겼다 — upgrade-check가 다시 알리지 않는다
        ev = events(e2, "engine.upgraded")[-1]
        self.assertTrue(ev["notified"])
        self.assertTrue(ev["ticket"])
        e2.upgrade_started()  # 마커가 없어졌으니 다시 보내지 않는다
        self.assertEqual(len(self.upgraded_tickets(e2)), 1)

    def settings_tickets(self, e):
        return [dict(r) for r in e.store.db.execute("SELECT id, title, body, data FROM tickets WHERE kind='incident' "
                                                    "AND to_addr='/Leader'").fetchall()
                if json.loads(r["data"]).get("kind") == "pack_settings"]

    def test_started_asks_leader_per_module_with_changed_settings(self):  # issue #314 — 묻기만, 홈은 그대로
        self.e.install("Leader")
        self.e.install("DV")
        agent = os.path.join(self.e.store.module("DV")["root"], "agent.toml")
        with open(agent, "a", encoding="utf-8") as f:
            f.write("\n# 홈만 고침\n")  # 홈 ≠ 새 팩(issue #368)
        with open(agent, encoding="utf-8") as f:
            before = f.read()
        patch = '@@ -1,2 +1,4 @@\n+[gates]\n+ops = "tools/x.py"'
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "gate (#300)"}],
               "packs": {"DV": ["agent.toml", "MODULE.md"], "ST": ["agent.toml"]}, "migrations": [],
               "settings": {"DV": [{"file": "agent.toml", "patch": patch}], "ST": [{"file": "agent.toml", "patch": "+x"}]}}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        e2 = Engine(self.dir)
        e2.upgrade_started()
        t = self.settings_tickets(e2)
        self.assertEqual(len(t), 1)  # ST는 설치되지 않았다
        self.assertIn("/DV 코어 팩 파일(agent.toml)", t[0]["title"])
        self.assertIn(patch, t[0]["body"])
        self.assertEqual(json.loads(t[0]["data"])["module"], "DV")
        with open(agent, encoding="utf-8") as f:
            self.assertEqual(f.read(), before)  # 엔진은 홈을 고치지 않는다
        self.assertEqual(events(e2, "engine.upgraded")[-1]["settings_tickets"], [t[0]["id"]])

    def test_upgraded_ticket_marks_files_handled_elsewhere(self):  # issue #496 — 같은 파일을 두 알림이 싣지 않게
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        with open(os.path.join(root, "agent.toml"), "a", encoding="utf-8") as f:
            f.write("\n# 홈만 고침\n")  # 홈 ≠ 새 팩 → 모듈별 알림
        with open(os.path.join(self.e.PACKS_DIR, "DV", "MODULE.md"), encoding="utf-8") as f:
            new_md = f.read()
        with open(os.path.join(root, "MODULE.md"), "w", encoding="utf-8") as f:
            f.write(new_md + "\n홈만 다른 끝 줄\n")  # 팩 변경이 이미 홈에 → 이미 들어 있음
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "고침"}],
               "packs": {"DV": ["agent.toml", "MODULE.md", "tools/x.py"]}, "migrations": [],
               "settings": {"DV": [{"file": "agent.toml", "patch": "+a"},
                                   {"file": "MODULE.md", "patch": "+b", "base": new_md}]}}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        e2 = Engine(self.dir)
        m = e2._upgrade_marker()
        first, _ = e2._pack_settings_tickets(m.get("base") or m["from"], m["to"], cmp["settings"])  # base만 옮긴 upgrade가 먼저 보냄
        e2.upgrade_started()
        self.assertEqual([t["id"] for t in self.settings_tickets(e2)], first)  # 다시 보내지 않는다(issue #437)
        t, = self.upgraded_tickets(e2)
        self.assertIn(f"/DV: 모듈별 알림 {first[0]}에서 처리 — agent.toml · 이미 홈에 들어 있음 — MODULE.md"
                      " · 홈에 없음(모듈이 뺌) — tools/x.py", t["body"])  # 홈에 사본이 없는 파일(issue #524)

    def test_upgraded_ticket_marks_files_missing_from_home(self):  # issue #524 — 모듈이 지운 팩 파일
        self.e.install("Leader")
        self.e.install("DV")
        root = self.e.store.module("DV")["root"]
        os.remove(os.path.join(root, "MODULE.md"))  # 모듈이 홈에서 뺌
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "고침"}],
               "packs": {"DV": ["MODULE.md", "CHARTER.md", "schemas/new.json"]}, "migrations": [],
               "settings": {"DV": [{"file": "schemas/new.json", "patch": "+{}", "base": ""}]}}  # 이번에 팩에 새로 생김
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        e2 = Engine(self.dir)
        e2.upgrade_started()
        t, = self.upgraded_tickets(e2)
        # 새 파일은 sync가 복사하지 않는 것(schemas)이라 홈에 없어도 상태 없이 — 모듈에 전해야 한다
        self.assertIn("/DV: CHARTER.md, schemas/new.json · 홈에 없음(모듈이 뺌) — MODULE.md\n", t["body"])

    def test_started_marks_pack_files_engine_applied(self):  # issue #317
        self.e.install("Leader")
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "고침"}], "packs": {"DV": ["MODULE.md", "tools/x.py"]},
               "migrations": []}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        with mock.patch.object(upgrade, "verify", lambda project: None):
            self.e.upgrade_switch()
        e2 = Engine(self.dir)
        e2.upgrade_started({"DV": ["MODULE.md"], "AU": ["skills/a/SKILL.md"]})
        t, = self.upgraded_tickets(e2)
        self.assertIn("/DV: tools/x.py · 엔진이 홈에 반영함 — MODULE.md", t["body"])
        self.assertIn("/AU: 엔진이 홈에 반영함 — skills/a/SKILL.md", t["body"])
        kinds = [json.loads(r["data"]).get("kind") for r in e2.store.db.execute(
            "SELECT data FROM tickets WHERE kind='incident'").fetchall()]
        self.assertNotIn("pack_files", kinds)  # 업그레이드 티켓에 적었으니 따로 알리지 않는다

    def test_started_without_upgrade_notifies_pack_files(self):  # issue #317 — 업그레이드 티켓이 없을 때
        self.e.install("Leader")
        self.e.upgrade_started({"LN": ["MODULE.md"]})
        t, = [r for r in self.e.store.db.execute("SELECT id, data FROM tickets WHERE kind='incident'").fetchall()
              if json.loads(r["data"]).get("kind") == "pack_files"]
        self.assertIn("/LN: MODULE.md", self.e.store.ticket_full(t["id"])["body"])
        self.e.upgrade_started({})
        self.assertEqual(len([r for r in self.e.store.db.execute("SELECT data FROM tickets WHERE kind='incident'")
                              if json.loads(r["data"]).get("kind") == "pack_files"]), 1)

    def test_started_without_packs_or_migrations_only_records(self):  # issue #231 — 할 일 없는 업그레이드
        self.e.install("Leader")
        commits = [{"sha": "bbbbbbb", "title": "고침 (#229)"}]
        with mock.patch.object(upgrade, "compare",
                               lambda url, base, head: {"commits": list(commits), "packs": {}, "migrations": []}):
            self.prepare_switch()
        self.e.upgrade_started()
        self.assertEqual(self.upgraded_tickets(self.e), [])
        ev = events(self.e, "engine.upgraded")[-1]
        self.assertEqual((ev["notified"], ev["ticket"], ev["commits"]), (False, None, commits))
        self.assertEqual(self.e.store.meta_get("upgrade:base"), NEW)  # 넘길 것이 없다 — upgrade-check가 다시 알리지 않는다

    def test_started_with_packs_all_synced_only_records(self):  # issue #419 — 팩 파일을 엔진이 모두 반영함
        self.e.install("Leader")
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "게이트 (#410)"}], "packs": {"AU": ["tools/audit-gate.py"]},
               "migrations": []}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        self.e.upgrade_started({"AU": ["tools/audit-gate.py"]})
        self.assertEqual([r for r in self.e.store.db.execute("SELECT id FROM tickets WHERE kind='incident'")], [])
        ev = events(self.e, "engine.upgraded")[-1]
        self.assertEqual((ev["notified"], ev["ticket"]), (False, None))
        self.assertEqual(self.e.store.meta_get("upgrade:base"), NEW)

    def test_started_with_packs_partly_synced_notifies(self):  # issue #419 — 반영 못 한 파일이 있으면 지금처럼
        self.e.install("Leader")
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "x"}], "packs": {"AU": ["tools/audit-gate.py", "MODULE.md"]},
               "migrations": []}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(cmp)):
            self.prepare_switch()
        self.e.upgrade_started({"AU": ["tools/audit-gate.py"]})
        self.assertEqual(len(self.upgraded_tickets(self.e)), 1)

    def test_started_without_commits_sends_nothing(self):  # issue #209 — 커밋 0개
        self.e.install("Leader")
        with mock.patch.object(upgrade, "compare", lambda url, base, head: {"commits": [], "packs": {}, "migrations": []}):
            self.prepare_switch()
        self.e.upgrade_started()
        self.assertEqual(self.upgraded_tickets(self.e), [])
        self.assertEqual(self.e.store.meta_get("upgrade:base"), OLD)

    def test_started_recompares_old_marker(self):  # issue #213 — 옛 엔진이 쓴 마커엔 base·commits·migrations가 없다
        self.e.install("Leader")
        self.prepare_switch()
        m = self.e._upgrade_marker()
        for k in ("base", "commits", "packs", "migrations"):
            m.pop(k, None)
        self.e._upgrade_marker(m)
        seen = []
        cmp = {"commits": [{"sha": "bbbbbbb", "title": "필수 칸 (#185)"}], "packs": {}, "migrations": ["#185: 이행"]}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: seen.append((base, head)) or dict(cmp)):
            self.e.upgrade_started()
        self.assertEqual(seen, [(OLD, NEW)])
        t = self.upgraded_tickets(self.e)
        self.assertEqual(len(t), 1)
        self.assertIn("#185: 이행", t[0]["body"])
        self.assertEqual(self.e.store.meta_get("upgrade:base"), NEW)

    def test_started_keeps_base_when_compare_fails(self):  # issue #213 — 못 본 변경을 다시 확인할 길을 남긴다
        self.e.install("Leader")
        fail = {"commits": None, "packs": None, "migrations": None, "error": "gh 실패"}
        with mock.patch.object(upgrade, "compare", lambda url, base, head: dict(fail)):
            self.prepare_switch()
            self.e.upgrade_started()
        t = self.upgraded_tickets(self.e)
        self.assertEqual(len(t), 1)
        self.assertIn("비교하지 못했어요", t[0]["body"])
        self.assertIn("옮기지 않았어요", t[0]["body"])
        self.assertEqual(self.e.store.meta_get("upgrade:base"), OLD)

    def test_migrations_are_added_items_only(self):  # issue #209 — 두 버전 차이의 더한 `- ` 줄
        patch = "@@ -5,2 +5,3 @@\n 설명\n - #185: 옛 항목\n+- #209: 새 항목\n+설명 줄\n-- #1: 지운 항목"
        files = [{"filename": "README.md", "patch": "+- 아님"}, {"filename": "MIGRATIONS.md", "patch": patch}]
        self.assertEqual(upgrade.migrations(files), ["#209: 새 항목"])
        self.assertEqual(upgrade.migrations([]), [])

    def test_switch_failure_rolls_back_install_and_db(self):
        self.e.install("Leader")
        self.prepare_switch()
        before = self.e.store.version()

        def verify(project):  # 새 엔진이 DB를 옮기고 나서 board 읽기에 실패했다
            con = sqlite3.connect(self.e.store.path)
            con.execute(f"PRAGMA user_version={before + 1}")
            con.commit()
            con.close()
            return "board 실패"
        with mock.patch.object(upgrade, "verify", verify), mock.patch.object(upgrade, "reinstall", self.bump):
            r = self.e.upgrade_switch()
        self.assertEqual((r["ok"], r["db_restored"]), (False, True))
        self.assertEqual((self.reinstalled[-1], self.inst["commit"]), (OLD, OLD))
        self.assertEqual(self.e.store.version(), before)
        self.assertIsNone(self.e._upgrade_marker())
        ev = events(self.e, "engine.upgrade_failed")[-1]
        self.assertTrue(ev["rolled_back"])
        self.assertIn("board 실패", ev["reason"])
        e2 = Engine(self.dir)  # 이전 엔진으로 다시 뜰 수 있다 — incident는 복원된 DB에 남는다
        self.assertEqual(len(e2.store.db.execute("SELECT 1 FROM tickets WHERE kind='incident'").fetchall()), 1)
        e2.upgrade_started()
        self.assertFalse(events(e2, "engine.upgraded"))

    def test_switch_failure_without_migration_keeps_db(self):
        self.prepare_switch()
        with mock.patch.object(upgrade, "verify", lambda project: "import 실패"), \
                mock.patch.object(upgrade, "reinstall", self.bump):
            r = self.e.upgrade_switch()
        self.assertEqual((r["ok"], r["db_restored"]), (False, False))
        self.assertEqual(self.inst["commit"], OLD)

    def test_restart_path_without_marker_is_noop(self):
        self.assertIsNone(self.e.upgrade_switch())
        self.assertIsNone(self.e.upgrade_started())


class PackFiles(unittest.TestCase):
    def test_charter_pack_lists_files_differing_from_home(self):
        d, e = project()
        e.install("DV")
        self.assertEqual(e.charter(pack="DV")["files"], [])
        with open(os.path.join(e.home("DV"), "MODULE.md"), "a") as f:
            f.write("\n홈에서 고침\n")
        os.remove(os.path.join(e.home("DV"), "agent.toml"))
        self.assertEqual(e.charter(pack="DV")["files"], ["MODULE.md", "agent.toml"])

    def test_pack_skills_are_installed_and_listed_when_changed(self):
        # issue #233: 팩의 skills/가 홈에 들어가고, 홈에서 바뀌면 차이 목록에 나온다
        d, e = project()
        e.install("Leader")
        skill = os.path.join(e.home("Leader"), "skills", "daily-report", "SKILL.md")
        self.assertTrue(os.path.isfile(skill))
        self.assertEqual(e.charter(pack="Leader")["files"], [])
        with open(skill, "a") as f:
            f.write("\n홈에서 고침\n")
        self.assertEqual(e.charter(pack="Leader")["files"], ["skills/daily-report/SKILL.md"])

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

    def run_main(self, gate_code, script=None):
        script = script or f"print('확인 결과'); raise SystemExit({gate_code})"
        with open(os.path.join(self.md, "agent.toml"), "w") as f:
            f.write(f'[gates]\nupgrade-check = [{json.dumps(sys.executable)}, "-c", {json.dumps(script)}]\n')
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

    def test_gate_receives_ticket(self):
        # issue #197 — 한 종류 안의 일을 data.action으로 거를 수 있게 TF_TICKET_ID와 표준 입력(티켓 보기)을 받는다
        FakeClient.ticket["data"] = {"action": "check_tf"}
        script = ("import json, os, sys; v = json.load(sys.stdin); print(os.environ['TF_TICKET_ID'], v['data']['action']); "
                  "raise SystemExit(0 if v['data']['action'] == 'check_tf' else 1)")
        self.assertEqual(self.run_main(0, script), [])
        self.assertIn("M-1 check_tf", FakeClient.calls[-1][1]["result"])
        FakeClient.ticket["data"] = {"action": "merge_pr"}
        seen = self.run_main(0, script)
        self.assertEqual(len(seen), 1)
        self.assertIn('"exit_code": 1', seen[0])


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
