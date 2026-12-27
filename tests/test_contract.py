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
            t = self.e.send("/Leader", "@up", "decision", {"question": "계약 변경", "module": mid, "approves": "contract"})
            self.e.done("@outer", t, "승인")
        else:
            frm = "/" + mid if isinstance(mid, str) and "," not in mid else "/Leader"
            t = self.e.send(frm, "/Leader", "decision", {"question": "계약 변경", "module": mid})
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

    SIG = {"type": "object", "required": ["signal"], "properties": {"signal": {
        "type": "object", "required": ["type", "subject"],
        "properties": {"type": {"type": "string", "enum": ["a", "b"]}, "subject": {"type": "string"}}}}}

    def _sig_module(self):
        import copy, json
        pack, _ = module(self.dir, "SG", ["sig"], schemas={"sig": json.dumps(self.SIG)})
        self.e.install(pack)
        path = os.path.join(self.e.home("SG"), "schemas", "sig.json")

        def write(schema):
            with open(path, "w") as f:
                json.dump(schema, f)
        return copy.deepcopy(self.SIG), write

    def test_dropping_required_field_needs_only_leader(self):  # issue #178
        s, write = self._sig_module()
        s["properties"]["signal"]["required"] = ["type"]
        write(s)
        r = self.e.update_contract("/DV", "SG", self._decision(False, mid="SG"))
        self.assertEqual((r["changed"], r["relaxed"]), (["sig"], ["sig"]))
        self.assertEqual(self.e.store.module("SG")["manifest"]["accepts"]["sig"], s)

    def test_other_schema_changes_need_leader(self):  # issue #185 — 형식은 모듈이 Leader와 협의해 정한다
        import copy
        _, write = self._sig_module()
        for edit in (lambda s: s["properties"]["signal"]["properties"].update(extra={"type": "string"}),
                     lambda s: s["properties"]["signal"]["properties"]["type"]["enum"].append("c"),
                     lambda s: s["properties"]["signal"]["required"].append("extra")):
            s = copy.deepcopy(self.SIG)
            edit(s)
            write(s)
            r = self.e.update_contract("/DV", "SG", self._decision(False, mid="SG"))
            self.assertEqual((r["changed"], r["relaxed"]), (["sig"], []))  # 완화는 아니지만 Leader 승인으로 된다
            self.assertEqual(self.e.store.module("SG")["manifest"]["accepts"]["sig"], s)
            self.SIG = s
        s = copy.deepcopy(self.SIG)
        del s["required"]  # 필수 목록을 통째로 빼도 완화
        write(s)
        self.assertEqual(self.e.update_contract("/DV", "SG", self._decision(False, mid="SG"))["relaxed"], ["sig"])

    def test_secrets_change_still_needs_human(self):  # issue #185 — 받는 종류 빼기·secrets는 그대로 사람 승인
        self._edit_home('[run]\n', '[run]\nsecrets = ["TOKEN"]\n')
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.update_contract("/DV", "ST", self._decision(False))
        self.assertTrue(self.e.update_contract("/DV", "ST", self._decision(True))["secrets_changed"])

    def test_summary_only_change_needs_leader(self):  # issue #140 — 계약 밖 소개 값도 등록본에 반영
        self._edit_home('version = "0.1.0"', 'version = "0.1.0"\nsummary = "새 소개"')
        self.e.refresh("ST")  # 깨워도 등록본은 그대로
        self.assertEqual(self.e.store.module("ST")["manifest"]["summary"], "")
        r = self.e.update_contract("/DV", "ST", self._decision(False))
        self.assertEqual(r["meta_changed"], ["summary"])
        self.assertEqual(next(d for d in self.e.directory() if d["address"] == "/ST")["summary"], "새 소개")
        with self.assertRaisesRegex(TFError, "바뀐 계약이 없어요"):
            self.e.update_contract("/DV", "ST", self._decision(False))

    def test_upgrade_applies_summary_when_home_already_matches_pack(self):  # issue #140
        for base in (self.pack, self.home):
            p = os.path.join(base, "module.toml")
            with open(p) as f:
                s = f.read()
            with open(p, "w") as f:
                f.write(s.replace('version = "0.1.0"', 'version = "0.1.0"\nsummary = "새 소개"'))
        r = self.e.upgrade_approved("/DV", self.pack, self._decision(False))
        self.assertEqual(r["files"], [])
        self.assertEqual(self.e.store.module("ST")["manifest"]["summary"], "새 소개")

    def test_approval_must_name_module(self):
        self._edit_home(None, '\n[[accepts]]\nkind = "summary"\n')
        with self.assertRaisesRegex(TFError, "data.module"):
            self.e.update_contract("/DV", "ST", self._decision(False, mid="Leader"))

    def test_approval_may_name_several_modules(self):  # issue #163 — 한 결정으로 여러 모듈 승인
        for mods in ("AU, ST ,LN", ["AU", "ST"]):
            self._edit_home(None, f'\n[[accepts]]\nkind = "k{len(mods)}"\n')
            self.e.update_contract("/DV", "ST", self._decision(False, mid=mods))
        self._edit_home(None, '\n[[accepts]]\nkind = "more"\n')
        for mods in ("AU, LN", ["AU", "LN"], "STX"):
            with self.assertRaisesRegex(TFError, "대상 모듈 ST가 들어 있어야"):
                self.e.update_contract("/DV", "ST", self._decision(False, mid=mods))
        self.e.update_contract("/DV", "ST", self._decision(False))  # 단일 값(기존 방식)

    def test_approval_module_may_be_address(self):  # issue #440 — "/ST"도 ST로 본다
        for i, mods in enumerate(("/ST", "/AU, ST", " /AU ,/ST", ["/ST"], ["AU", "/ST"])):
            self._edit_home(None, f'\n[[accepts]]\nkind = "a{i}"\n')
            self.e.update_contract("/DV", "ST", self._decision(False, mid=mods))
        self._edit_home(None, '\n[[accepts]]\nkind = "more"\n')
        for mods in ("/AU, LN", ["/AU"], "//STX"):
            with self.assertRaisesRegex(TFError, "대상 모듈 ST가 들어 있어야"):
                self.e.update_contract("/DV", "ST", self._decision(False, mid=mods))

    def test_rejection_names_missing_condition(self):  # issue #133 — 어느 조건이 모자란지와 실제 값을 적는다
        self._edit_home('[[accepts]]\nkind = "record"\n', "")
        rep = self.e.send("/ST", "/Leader", "report", {"module": "ST"})
        self.e.take("/Leader", rep)
        self.e.done("/Leader", rep, "봤음")
        with self.assertRaisesRegex(TFError, f"{rep}는 report — 승인 티켓은 decision"):
            self.e.update_contract("/DV", "ST", rep)
        open_ = self.e.send("/ST", "/Leader", "decision", {"question": "계약 변경", "module": "ST"})
        with self.assertRaisesRegex(TFError, f"{open_}는 todo 상태"):
            self.e.update_contract("/DV", "ST", open_)
        with self.assertRaisesRegex(TFError, "data.module이 AR — 대상 모듈 ST"):
            self.e.update_contract("/DV", "ST", self._decision(True, mid="AR"))
        with self.assertRaisesRegex(TFError, "/Leader가 답한 decision — 이 변경은 사람 승인"):
            self.e.update_contract("/DV", "ST", self._decision(False))
        with self.assertRaisesRegex(TFError, "T-404가 없어요"):
            self.e.update_contract("/DV", "ST", "T-404")

    def test_help_shows_approval_conditions(self):  # issue #133
        import contextlib, io
        from taskforce import cli
        for cmd in ("install", "uninstall", "update-contract", "update-charter"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit):
                cli.tf_main([cmd, "-h"])
            text = " ".join(buf.getvalue().split())
            self.assertIn("kind=decision", text, cmd)
            self.assertIn("data.module=대상 모듈", text, cmd)

    def test_new_module_install_needs_human(self):
        pack, _ = module(self.dir, "AR", ["design-request"])
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.install_approved("/DV", pack, self._decision(False, mid="AR"))
        self.assertEqual(self.e.install_approved("/DV", pack, self._decision(True, mid="AR")), "AR")

    def test_unchecked_schema_keywords_are_warned(self):  # issue #96
        pack, _ = module(self.dir, "MEMO", ["memo"],
                         schemas={"memo": '{"type": "object", "required": [], "maxProperties": 1}'})
        self.e.install(pack)
        ev = self.e.observe("@outer", type_prefix="module.installed")[-1]
        self.assertEqual(ev["schema_warnings"], ["memo body: maxProperties"])

    def test_kinds_without_spec_are_warned(self):  # issue #185 — 받는 종류마다 object 스키마와 required를 적는다
        pack, _ = module(self.dir, "SP", ["full", "noreq", "none"], timers=(("tick", "1h"),), schemas={
            "full": '{"type": "object", "required": []}', "noreq": '{"type": "object"}'})
        self.e.install(pack)
        ev = self.e.observe("@outer", type_prefix="module.installed")[-1]
        self.assertEqual(ev["schema_warnings"], [  # @timer 전용 종류(tick)·기본 improve는 빼고 본다
            "none: 받는 형식을 object 스키마로 적어 주세요(required 포함)",
            "noreq: 스키마에 required(필수 칸 목록, 없으면 [])를 적어 주세요"])
        self._edit_home(None, '\n[[accepts]]\nkind = "summary"\n')
        self.assertIn("summary: 받는 형식을 object 스키마로 적어 주세요(required 포함)",
                      self.e.update_contract("/DV", "ST", self._decision(False))["schema_warnings"])

    def test_core_packs_spell_out_their_formats(self):  # issue #185 — 코어 팩은 경고가 없어야 한다
        from taskforce import manifest as mf
        from taskforce.core import Engine
        for name in Engine.bundled_packs():
            m = mf.load(os.path.join(Engine.PACKS_DIR, name, "module.toml"))
            self.assertEqual(Engine.schema_warnings(m), [], name)

    def test_start_tells_leader_about_modules_without_spec(self):  # issue #206 — 옛 등록본도 시작 때 알린다
        def incidents():
            return [(r["id"], r["status"]) for r in self.e.store.db.execute(
                "SELECT id, status FROM tickets WHERE to_addr='/Leader' AND kind='incident' ORDER BY id")]
        warns = self.e.check_schemas()
        self.assertEqual(sorted(warns), ["DV", "Leader", "ST"])
        (first, status), = incidents()
        t = self.e.store.ticket_full(first)
        self.assertEqual((status, t["data"]["kind"], t["data"]["module"]), ("todo", "schema_missing", "DV, Leader, ST"))
        self.assertIn("record: 받는 형식을 object 스키마로", t["body"])
        self.e.check_schemas()                      # 같은 내용이면 다시 보내지 않는다
        self.assertEqual(len(incidents()), 1)
        self.e.install(module(self.dir, "AR", ["design-request"])[0])
        self.e.check_schemas()                      # 내용이 바뀌면 앞 것을 닫고 새로 하나
        (a, sa), (b, sb) = incidents()
        self.assertEqual((a, sa, sb), (first, "cancelled", "todo"))
        self.assertIn("/AR", self.e.store.ticket(b)["body"])

    def test_start_applies_schema_changes_from_core_pack(self):  # issue #221
        import json
        import shutil
        import tempfile
        packs = tempfile.mkdtemp(prefix="tf-packs-")
        self.e.PACKS_DIR = packs
        old = {"type": "object", "required": ["a"], "properties": {"a": {"type": "string"}}}
        pack, _ = module(packs, "SG", ["sig", "own", "gone"], schemas={k: json.dumps(old) for k in ("sig", "own", "gone")})
        self.e.install(pack)
        shutil.move(pack, os.path.join(packs, "SG"))
        pack, home = os.path.join(packs, "SG"), self.e.home("SG")
        self.assertEqual(self.e.sync_pack_contracts(), {})        # 처음에는 지금 팩을 기록만 한다
        own = dict(old, required=[])                             # 모듈이 일부러 다르게 둔 종류
        self._write(home, "schemas/own.json", json.dumps(own))
        self.e.update_contract("/DV", "SG", self._decision(False, mid="SG"))
        new = dict(old, required=["a", "b"])
        for k in ("sig", "own"):
            self._write(pack, f"schemas/{k}.json", json.dumps(new))
        self.assertEqual(self.e.sync_pack_contracts(), {"SG": ["sig"]})
        acc = self.e.store.module("SG")["manifest"]["accepts"]
        self.assertEqual((acc["sig"], acc["own"], acc["gone"]), (new, own, old))
        with open(os.path.join(home, "schemas", "sig.json")) as f:
            self.assertEqual(json.load(f), new)
        t, = self.e.store.db.execute("SELECT id FROM tickets WHERE to_addr='/Leader' AND kind='incident' "
                                     "AND data LIKE '%pack_contract%'").fetchall()
        self.assertIn("/SG: sig", self.e.store.ticket_full(t["id"])["body"])
        self.assertEqual(self.e.sync_pack_contracts(), {})        # 같은 팩이면 다시 하지 않는다
        self._write(home, "schemas/gone.json", json.dumps(dict(old, required=[])))  # 홈에 등록 전 고침이 있으면
        self._write(pack, "schemas/gone.json", json.dumps(new))
        self.assertEqual(self.e.sync_pack_contracts(), {})        # 모듈의 고침을 덮지 않는다
        self.assertEqual(self.e.store.module("SG")["manifest"]["accepts"]["gone"], old)

    def test_start_applies_unmodified_pack_files(self):  # issue #317
        import shutil
        import tempfile
        packs = tempfile.mkdtemp(prefix="tf-packs-")
        self.e.PACKS_DIR = packs
        pack, _ = module(packs, "SG", ["sig"])
        for f in ("MODULE.md", "skills/a/SKILL.md", "tools/own.py", "CHARTER.md", "notes/x.md"):
            self._write(pack, f, "old\n")
        self.e.install(pack)
        shutil.move(pack, os.path.join(packs, "SG"))
        pack, home = os.path.join(packs, "SG"), self.e.home("SG")
        self.assertEqual(self.e.sync_pack_files(), {})              # 처음에는 지금 팩을 기록만 한다
        self._write(home, "tools/own.py", "mine\n")                  # 모듈이 고친 파일
        os.remove(os.path.join(home, "notes/x.md"))                  # 모듈이 지운 파일
        for f in ("MODULE.md", "skills/a/SKILL.md", "tools/own.py", "CHARTER.md", "notes/x.md", "tools/new.py",
                  "skills/b/SKILL.md", "schemas/new.json"):
            self._write(pack, f, "new\n")
        with open(os.path.join(pack, "agent.toml"), "a") as f:   # 설정은 pack_settings가 묻는다(issue #314)
            f.write("\n# new\n")
        self.assertEqual(self.e.sync_pack_files(),                  # 완전히 새 파일도 복사한다(issue #376)
                         {"SG": ["MODULE.md", "skills/a/SKILL.md", "skills/b/SKILL.md", "tools/new.py"]})
        read = lambda f: open(os.path.join(home, f)).read()  # noqa: E731
        self.assertEqual([read(f) for f in ("MODULE.md", "skills/a/SKILL.md", "tools/own.py", "CHARTER.md",
                                            "tools/new.py", "skills/b/SKILL.md")],
                         ["new\n", "new\n", "mine\n", "old\n", "new\n", "new\n"])
        self.assertFalse(os.path.exists(os.path.join(home, "notes/x.md")))   # 모듈이 지운 파일은 되살리지 않는다
        self.assertFalse(os.path.exists(os.path.join(home, "schemas/new.json")))
        self.assertEqual(self.e.sync_pack_files(), {})              # 같은 팩이면 다시 하지 않는다

    # --- 설치된 모듈의 코드 갱신(issue #26) ---
    def _write(self, base, rel, text):
        p = os.path.join(base, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def _read(self, rel):
        with open(os.path.join(self.home, rel)) as f:
            return f.read()

    def test_upgrade_code_only_needs_leader_and_keeps_state(self):
        self._write(self.pack, "run.py", "v1")
        self._write(self.home, "run.py", "v1")
        self._write(self.home, "state.json", "{}")          # 실행 중 쌓인 상태
        self._write(self.home, "notes/a.md", "memo")
        self._write(self.home, "old.py", "legacy")          # 팩에서 빠진 코드 — 남긴다
        self._write(self.pack, "run.py", "v2")
        self._write(self.pack, "lib/util.py", "new")
        with self.assertRaisesRegex(TFError, "등록 담당"):
            self.e.upgrade_approved("/Leader", self.pack, self._decision(False))
        r = self.e.upgrade_approved("/DV", self.pack, self._decision(False))
        self.assertEqual(sorted(r["files"]), ["lib/util.py", "run.py"])
        self.assertFalse(r["contract_changed"])
        self.assertEqual(self._read("run.py"), "v2")
        self.assertEqual(self._read("state.json"), "{}")
        self.assertEqual(self._read("notes/a.md"), "memo")
        self.assertEqual(self._read("old.py"), "legacy")
        with open(self.e.events_path) as f:
            self.assertIn('"module.upgraded"', f.read())
        with self.assertRaisesRegex(TFError, "바꿀 것이 없어요"):
            self.e.upgrade_approved("/DV", self.pack, self._decision(False))

    def test_upgrade_contract_change_follows_contract_rules(self):
        p = os.path.join(self.pack, "module.toml")
        with open(p) as f:
            s = f.read()
        with open(p, "w") as f:
            f.write(s.replace('[[accepts]]\nkind = "recall"\n', "").replace('version = "0.1.0"', 'version = "0.2.0"'))
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.upgrade_approved("/DV", self.pack, self._decision(False))
        self.assertEqual(self._read("module.toml"), s)  # 거절되면 홈은 그대로
        r = self.e.upgrade_approved("/DV", self.pack, self._decision(True))
        self.assertTrue(r["contract_changed"])
        m = self.e.store.module("ST")
        self.assertEqual(m["version"], "0.2.0")
        self.assertNotIn("recall", m["manifest"]["accepts"])

    def test_upgrade_needs_installed_module(self):
        pack, _ = module(self.dir, "AR", ["design-request"])
        with self.assertRaisesRegex(TFError, "설치돼 있지 않아요"):
            self.e.upgrade_approved("/DV", pack, self._decision(True, mid="AR"))


if __name__ == "__main__":
    unittest.main()
