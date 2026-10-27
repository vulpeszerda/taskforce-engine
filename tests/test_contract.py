"""설치·계약 변경 — 홈은 프로젝트 버전 관리 밖, 받는 종류 추가는 Leader 승인, 빼기·변경·secrets는 사람 승인(T-0095)."""
import os
import unittest

from taskforce.core import TFError

from helpers import module, project


class Contract(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("DV", ["build", "ops"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.pack, _ = module(self.dir, "ST", ["record", "recall"])  # 팩(원본 틀)
        self.e.install(self.pack)
        self.home = self.e.home("ST")

    def test_install_puts_home_outside_project_vcs(self):
        self.assertEqual(self.home, os.path.join(self.e.dir, "homes", "ST"))
        with open(os.path.join(self.e.dir, ".gitignore")) as f:
            self.assertIn("homes/", f.read())
        with self.assertRaisesRegex(TFError, "이미 설치"):
            self.e.install(self.pack)

    def _edit_home(self, old, new):
        p = os.path.join(self.home, "module.toml")
        with open(p) as f:
            s = f.read()
        with open(p, "w") as f:
            f.write(s.replace(old, new) if old else s + new)

    def _decision(self, decided_by_human, mid="ST"):
        if decided_by_human:
            t = self.e.send("/Leader", "@up", "decision", {"question": "계약 변경", "module": mid})
            self.e.done("@outer", t, "승인")
        else:
            t = self.e.send("/" + mid, "/Leader", "decision", {"question": "계약 변경", "module": mid})
            self.e.take("/Leader", t)
            self.e.done("/Leader", t, "승인")
        return t

    def test_add_kind_needs_only_leader(self):
        self._edit_home(None, '\n[[accepts]]\nkind = "summary"\n')
        with self.assertRaisesRegex(TFError, "등록 담당"):
            self.e.update_contract("/Leader", "ST", self._decision(False))
        r = self.e.update_contract("/DV", "ST", self._decision(False))
        self.assertEqual(r["added"], ["summary"])
        self.assertIn("summary", self.e.store.module("ST")["manifest"]["accepts"])

    def test_remove_kind_needs_human(self):
        self._edit_home('[[accepts]]\nkind = "record"\n', "")
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.update_contract("/DV", "ST", self._decision(False))
        r = self.e.update_contract("/DV", "ST", self._decision(True))
        self.assertEqual(r["removed"], ["record"])
        self.assertNotIn("record", self.e.store.module("ST")["manifest"]["accepts"])

    def test_approval_must_name_module(self):
        self._edit_home(None, '\n[[accepts]]\nkind = "summary"\n')
        with self.assertRaisesRegex(TFError, "body.module"):
            self.e.update_contract("/DV", "ST", self._decision(False, mid="Leader"))

    def test_new_module_install_needs_human(self):
        pack, _ = module(self.dir, "AR", ["design-request"])
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.install_approved("/DV", pack, self._decision(False, mid="AR"))
        self.assertEqual(self.e.install_approved("/DV", pack, self._decision(True, mid="AR")), "AR")


if __name__ == "__main__":
    unittest.main()
