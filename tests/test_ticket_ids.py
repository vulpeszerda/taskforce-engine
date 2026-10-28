"""티켓 번호 = 받는 쪽 접두어 + 번호(issue #36) — 0 채우기 없음, 접두어마다 따로 센다, 옛 T- 티켓과 공존."""
import json
import os
import time
import unittest

from taskforce import manifest as mf

from helpers import module, project


def _set_prefix(path, prefix):
    with open(path) as f:
        text = f.read()
    with open(path, "w") as f:
        f.write(text.replace('version = "0.1.0"', f'version = "0.1.0"\nprefix = "{prefix}"', 1))


class TicketIds(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report"]), ("AU", ["audit-request"]),
                         ("ST", ["record"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def test_prefix_per_receiver_without_padding(self):
        self.assertEqual(self.e.send("/Leader", "/AU", "audit-request", {}), "AU-1")
        self.assertEqual(self.e.send("/Leader", "/AU", "audit-request", {}), "AU-2")
        self.assertEqual(self.e.send("/AU", "/ST", "record", {}), "ST-1")
        self.assertEqual(self.e.send("/AU", "/Leader", "report", {}), "LEADER-1")
        self.assertEqual(self.e.send("/Leader", "/AU", "audit-request", {}), "AU-3")

    def test_up_uses_UP(self):
        self.assertEqual(self.e.send("/Leader", "@up", "decision", {}), "UP-1")
        self.assertEqual(self.e.send("/AU", "@up:AU", "report", {}), "UP-2")

    def test_manifest_prefix(self):
        md, p = module(self.dir, "Audit2", ["audit-request"])
        _set_prefix(p, "AX")
        self.e.register(p)
        self.assertEqual(self.e.send("/Leader", "/Audit2", "audit-request", {}), "AX-1")

    def test_prefix_change_applies_to_new_tickets(self):
        old = self.e.send("/Leader", "/AU", "audit-request", {})
        _set_prefix(os.path.join(self.dir, "modules", "AU", "module.toml"), "AUD")
        self.e.refresh("AU")
        self.assertEqual(self.e.send("/Leader", "/AU", "audit-request", {}), "AUD-1")
        self.assertEqual(self.e.store.ticket(old)["id"], "AU-1")  # 기존 번호는 그대로

    def test_prefix_validation(self):
        for bad in ("au", "A", "TOOLONGPFX", "A-B"):
            md, p = module(self.dir, "Bad", [])
            _set_prefix(p, bad)
            with self.assertRaisesRegex(mf.ManifestError, "prefix"):
                mf.load(p)
        self.assertEqual(mf.default_prefix("my_mod-2"), "MYMOD2")

    def test_prefix_is_not_contract(self):
        _set_prefix(os.path.join(self.dir, "modules", "AU", "module.toml"), "AUD")
        d = self.e.contract_diff("AU")
        self.assertFalse(d["added"] or d["removed"] or d["changed"] or d["secrets_changed"])

    def test_coexists_with_old_T_tickets(self):
        # 옛 형식 티켓이 남아 있는 DB — 새 번호와 섞여도 찾고 블로커로 쓸 수 있다
        now = time.time()
        self.e.store.db.execute(
            "INSERT INTO tickets(id,from_addr,to_addr,queue,kind,priority,status,body,trace,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("T-000123", "/Leader", "/AU", "inbox", "audit-request", "P2", "todo", json.dumps({}), ":T-000123",
             now, now))
        self.e.store.meta_set("seq:T", 123)
        new = self.e.send("/AU", "/ST", "record", {}, blocks="T-000123")
        self.assertEqual(new, "ST-1")
        self.assertEqual(self.e.store.ticket(new)["trace"], ":T-000123")
        self.assertEqual(self.e.send("/Leader", "/AU", "audit-request", {}), "AU-1")

    def test_humanboard_reads_new_ids(self):
        from taskforce import humanboard
        tid = self.e.send("/Leader", "@up", "decision", {})
        out = humanboard.apply(self.e, f"결정 보드 답변\n- {tid} | 채택 | 좋아요")
        self.assertEqual(out, [(tid, "채택", "처리")])
        self.assertEqual(self.e.store.ticket(tid)["status"], "done")

    def test_core_packs_declare_prefix(self):
        from taskforce.core import Engine
        for name in Engine.bundled_packs():
            m = mf.load(os.path.join(Engine.PACKS_DIR, name, "module.toml"))
            self.assertEqual(m["prefix"], name.upper())


if __name__ == "__main__":
    unittest.main()
