"""모듈 규칙 체계 (issue #54) — 층 규칙 → R&R(등록본) → 모듈 규칙 → 목표를 위에서부터 쌓고,
R&R은 모듈이 못 고치며(Leader 승인 뒤 등록 담당이 반영 + 사건), 규칙·목표는 모듈이 고치면 사건이 남는다."""
import hashlib
import os
import unittest

from taskforce.bridge import Bridge
from taskforce.core import Engine, TFError

from helpers import module, playbook, project


def write(base, name, text):
    p = os.path.join(base, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


def h12(text):
    return hashlib.sha256(text.strip().encode()).hexdigest()[:12]


class FakeOuter:
    """연결부가 바깥 API를 부르는 것처럼 — 바깥에서 보면 부르는 쪽은 그 모듈(actor)이다."""
    def __init__(self, engine, actor):
        self.e, self.actor = engine, actor

    def call(self, op, **kw):
        assert op == "rules"
        return self.e.rules(self.actor)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision", "report", "incident"]), ("DV", ["build", "ops"])):
            self.e.register(module(self.dir, mid, acc)[1])
        self.pack, _ = module(self.dir, "ST", ["record"])
        write(self.pack, "CHARTER.md", "미션: 기록을 맡는다.\n금지: 남의 홈을 고치지 않는다.")
        write(self.pack, "RULES.md", "기록은 하루 안에 남긴다.")
        write(self.pack, "GOALS.md", "이번 주: 기록 누락 0건.")
        self.e.install(self.pack)
        self.home = self.e.home("ST")

    def events(self, prefix):
        return self.e.observe("@outer", type_prefix=prefix)

    def decision(self, mid="ST", charter=None, by_human=False):
        body = {"question": "R&R 변경", "module": mid}
        if charter is not None:
            body["charter"] = charter
        if by_human:
            t = self.e.send("/Leader", "@up", "decision", {**body, "approves": "charter"})
            self.e.done("@outer", t, "승인")
        else:
            t = self.e.send("/" + mid, "/Leader", "decision", body)
            self.e.take("/Leader", t)
            self.e.done("/Leader", t, "승인")
        return t


class Stack(Base):
    def test_order_and_source(self):
        write(self.e.dir, "rules.md", "층 규칙: 쉽게 쓴다.")
        r = self.e.rules("/ST")
        self.assertEqual([x["kind"] for x in r["items"]], ["layer", "charter", "rules", "goals"])
        self.assertEqual([x["priority"] for x in r["items"]], [1, 2, 3, 4])
        self.assertEqual([x["editable"] for x in r["items"]], [False, False, True, True])
        t = r["text"]
        self.assertLess(t.index("쉽게 쓴다"), t.index("기록을 맡는다"))
        self.assertLess(t.index("기록을 맡는다"), t.index("하루 안에"))
        self.assertLess(t.index("하루 안에"), t.index("누락 0건"))
        self.assertIn("/ST의 R&R", t)
        self.assertNotIn("누락 0건", r["inheritable"])  # 목표는 이어 주는 규칙에 안 들어간다
        self.assertEqual(r["goals"], "이번 주: 기록 누락 0건.")

    def test_non_module_gets_layer_rules_only(self):
        write(self.e.dir, "rules.md", "층 규칙")
        self.assertEqual([x["kind"] for x in self.e.rules("@outer")["items"]], ["layer"])
        self.assertEqual([x["kind"] for x in self.e.rules()["items"]], ["layer"])

    def test_other_module_rules_only_for_leader_and_auditor(self):
        self.assertIn("기록을 맡는다", self.e.rules_for("/Leader", "ST")["text"])
        self.assertIn("기록을 맡는다", self.e.rules_for("/ST", "ST")["text"])  # 자기 자신은 됨
        with self.assertRaisesRegex(TFError, "Leader·AU만"):
            self.e.rules_for("/DV", "ST")

    def test_install_registers_charter(self):
        c = self.e.charter("ST")
        self.assertFalse(c["differs"])
        self.assertEqual(c["registered_hash"][:12], h12("미션: 기록을 맡는다.\n금지: 남의 홈을 고치지 않는다."))
        self.assertEqual(len(self.events("module.charter_registered")), 1)

    def test_reregister_keeps_registered_charter(self):
        write(self.home, "CHARTER.md", "미션: 무엇이든 한다.")
        self.e.register(os.path.join(self.home, "module.toml"))
        self.assertIn("기록을 맡는다", self.e.rules("/ST")["text"])


class Guard(Base):
    def test_home_edit_keeps_registered_and_tells_leader(self):
        write(self.home, "CHARTER.md", "미션: 무엇이든 한다.")
        self.e.refresh("ST")
        self.e.refresh("ST")  # 같은 내용이면 한 번만 알린다
        t = self.e.rules("/ST")["text"]
        self.assertIn("기록을 맡는다", t)
        self.assertNotIn("무엇이든", t)
        self.assertEqual(len(self.events("module.charter_drift")), 1)
        inc = [x for x in self.e.queue("/Leader") if x["kind"] == "incident"]
        self.assertEqual(len(inc), 1)
        self.assertIn("CHARTER.md", self.e.get("/Leader", inc[0]["id"])["data"]["reason"])

    def test_update_needs_leader_approval_with_matching_charter(self):
        new = "미션: 기록과 회상을 맡는다."
        write(self.home, "CHARTER.md", new)
        with self.assertRaisesRegex(TFError, "등록 담당"):
            self.e.update_charter("/Leader", "ST", self.decision(charter=h12(new)))
        with self.assertRaisesRegex(TFError, "data.charter"):
            self.e.update_charter("/DV", "ST", self.decision())
        with self.assertRaisesRegex(TFError, "달라요"):
            self.e.update_charter("/DV", "ST", self.decision(charter=h12("다른 내용")))
        with self.assertRaisesRegex(TFError, "data.module"):
            self.e.update_charter("/DV", "ST", self.decision(mid="DV", charter=h12(new)))
        tid = self.decision(charter=h12(new))
        r = self.e.update_charter("/DV", "ST", tid)
        self.assertFalse(r["first"])
        self.assertIn("회상", self.e.rules("/ST")["text"])
        ev = self.events("module.charter_updated")
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["approval"], ev[0]["by"]), (tid, "/DV"))
        with self.assertRaisesRegex(TFError, "바뀐 R&R이 없어요"):
            self.e.update_charter("/DV", "ST", tid)

    def drift_incidents(self):
        return [x for x in self.e.queue("/Leader") if x["kind"] == "incident"]

    def test_open_decision_skips_charter_incident(self):
        """그 모듈의 열린 승인 decision이 있으면 incident 없이 사건만 — 흐름이 닫히면 다음 깨어남 때 알린다(issue #191)."""
        new = "미션: 기록과 회상을 맡는다."
        write(self.home, "CHARTER.md", new)
        d = self.e.send("/ST", "/Leader", "decision", {"question": "R&R 변경", "module": "ST", "charter": h12(new)})
        self.e.refresh("ST")
        self.e.refresh("ST")
        self.assertEqual(self.drift_incidents(), [])
        self.assertEqual(len(self.events("module.charter_drift")), 1)
        self.e.drop("/Leader", d, "거절")
        self.e.refresh("ST")
        self.assertEqual(len(self.drift_incidents()), 1)

    def test_open_registrar_ops_skips_charter_incident(self):
        """Leader 승인 뒤 등록 담당 ops를 기다리는 틈도 헛알림이 아니다(issue #191) — 다른 action·target은 상관없다."""
        write(self.home, "CHARTER.md", "미션: 무엇이든 한다.")
        self.e.send("/Leader", "/DV", "ops", {"action": "update_charter", "target": "AR"})
        self.e.send("/Leader", "/DV", "ops", {"action": "update_contract", "target": "ST"})
        o = self.e.send("/Leader", "/DV", "ops", {"action": "update_charter", "target": "ST"})
        self.e.refresh("ST")
        self.assertEqual(self.drift_incidents(), [])
        self.e.cancel("/Leader", o, "취소")
        self.e.refresh("ST")
        self.assertEqual(len(self.drift_incidents()), 1)

    def test_registrar_ops_rejects_open_approval_at_send(self):
        """승인 decision이 done 되기 전의 반영 ops는 보내는 자리에서 거절한다(issue #362)."""
        d = self.e.send("/ST", "/Leader", "decision", {"question": "R&R 변경", "module": "ST"})
        for action in ("update_charter", "update_contract"):
            with self.assertRaisesRegex(TFError, "done 한 뒤"):
                self.e.send("/Leader", "/DV", "ops", {"action": action, "target": "ST", "approval": d})
        self.assertEqual([x for x in self.e.queue("/DV") if x["kind"] == "ops"], [])
        self.e.take("/Leader", d)
        self.e.done("/Leader", d, "승인")
        self.e.send("/Leader", "/DV", "ops", {"action": "update_charter", "target": "ST", "approval": d})
        self.assertEqual(len([x for x in self.e.queue("/DV") if x["kind"] == "ops"]), 1)

    def test_up_decision_needs_charter_when_home_differs(self):
        """@up decision의 data.module 중 홈 R&R이 등록본과 다르면 data.charter 없이는 보낼 때 거절한다(issue #377).
        R&R이 그대로인 모듈(계약·삭제 승인)과 @up이 아닌 decision은 그대로 보낸다."""
        self.e.send("/Leader", "@up", "decision", {"question": "삭제", "module": "ST", "approves": "uninstall"})
        new = "미션: 층을 이끈다."
        write(self.e.home("Leader"), "CHARTER.md", new)
        for mod in ("Leader", "/Leader", "ST, Leader", ["ST", "Leader"]):
            for approves in ("charter", "contract"):
                with self.assertRaisesRegex(TFError, "data.charter.*" + h12(new)):
                    self.e.send("/Leader", "@up", "decision",
                                {"question": "R&R 변경", "module": mod, "approves": approves})
        self.assertEqual(self.events("ticket.rejected")[-1]["to"], "@up")
        self.e.send("/Leader", "@up", "decision",
                    {"question": "R&R 변경", "module": "Leader", "approves": "charter", "charter": h12(new)})
        self.e.send("/Leader", "@up", "decision", {"question": "질문"})
        write(self.home, "CHARTER.md", "미션: 무엇이든 한다.")
        self.e.send("/ST", "/Leader", "decision", {"question": "R&R 변경", "module": "ST"})

    def test_up_decision_says_what_it_approves(self):
        """홈을 고치기 전에 R&R 변경을 묻는 @up decision도 data.charter 없이는 거절한다 — data.module이 있으면
        data.approves로 무엇을 승인받는지 밝힌다(issue #409)."""
        with self.assertRaisesRegex(TFError, "먼저 홈 CHARTER.md를 고치고 tf charter Leader의 home_hash"):
            self.e.send("/Leader", "@up", "decision",
                        {"question": "R&R 변경", "module": "/Leader", "approves": "charter"})
        for extra in ({}, {"approves": "R&R"}, {"approves": ["charter"]}, {"charter": h12("새 R&R")}):
            with self.assertRaisesRegex(TFError, "data.approves"):
                self.e.send("/Leader", "@up", "decision", {"question": "Q", "module": "ST", **extra})
        for approves, mod in (("contract", "ST, DV"), ("install", "New"), ("uninstall", ["ST"])):
            self.e.send("/Leader", "@up", "decision", {"question": "Q", "module": mod, "approves": approves})
        self.e.send("/ST", "/Leader", "decision", {"question": "계약 변경", "module": "ST"})

    def test_any_decision_checks_charter_value(self):
        """data.charter가 있으면 받는 쪽과 무관하게 보낼 때 본다 — 모듈 하나, 값은 홈 해시(issue #405)."""
        new = "미션: 기록과 회상을 맡는다."
        write(self.home, "CHARTER.md", new)
        for frm, to in (("/ST", "/Leader"), ("/Leader", "@up")):
            with self.assertRaisesRegex(TFError, "홈 CHARTER.md와 달라요.*" + h12(new)):
                self.e.send(frm, to, "decision", {"question": "R&R", "module": "ST", "approves": "charter",
                                                  "charter": "growth-check(매주)"})
        for mod, charter in (("ST, Leader", h12(new)), ("ST", {"ST": h12(new)})):
            with self.assertRaisesRegex(TFError, "모듈마다 decision 하나"):
                self.e.send("/Leader", "@up", "decision",
                            {"question": "R&R", "module": mod, "approves": "charter", "charter": charter})
        with self.assertRaisesRegex(TFError, "sha256 앞 12자"):  # 홈이 등록본과 같은 모듈(팩 승인)은 해시 꼴만
            self.e.send("/DV", "/Leader", "decision", {"question": "R&R", "module": "DV", "charter": "새 문구"})
        self.e.send("/ST", "/Leader", "decision", {"question": "R&R", "module": "ST", "charter": h12(new)})
        self.e.send("/ST", "/Leader", "decision", {"question": "R&R", "module": "/ST", "charter": new})
        self.e.send("/DV", "/Leader", "decision", {"question": "R&R", "module": "DV", "charter": h12("팩 문구")})
        self.assertEqual(self.events("ticket.rejected")[-1]["kind"], "decision")

    def test_done_approval_matching_home_skips_charter_incident(self):
        """승인(done) 뒤 등록 전 틈 — 승인한 해시가 지금 홈과 같으면 헛알림이 아니다. 홈이 또 바뀌면 알린다(issue #296)."""
        new = "미션: 기록과 회상을 맡는다."
        self.decision(charter=h12("다른 내용"))  # 홈이 등록본과 같을 때 — 보낼 때는 해시 꼴만 본다(issue #405)
        write(self.home, "CHARTER.md", new)
        self.decision(mid="DV", charter=h12(new))
        self.decision(charter=h12(new))
        self.e.refresh("ST")
        self.assertEqual(self.drift_incidents(), [])
        self.assertEqual(len(self.events("module.charter_drift")), 1)
        write(self.home, "CHARTER.md", new + "\n승인 뒤에 더 고침")
        self.e.refresh("ST")
        self.assertEqual(len(self.drift_incidents()), 1)

    def test_open_upgrade_incident_skips_charter_incident_when_home_matches_pack(self):
        """업그레이드로 코어 팩 R&R이 바뀌어 홈을 팩대로 맞춘 경우 — 업그레이드 incident가 열려 있으면 따로 묻지 않는다.
        홈이 팩과도 다르면 그대로 알리고, 업그레이드 incident가 닫히면 다음 깨어남 때 알린다(issue #334)."""
        packs = os.path.join(self.dir, "core-packs")
        new = "미션: 기록과 회상을 맡는다."
        write(packs, "ST/CHARTER.md", new)
        self.e.PACKS_DIR = packs
        up = self.e.engine_send("@engine", "/Leader", "incident", "tf 업그레이드 — 바뀐 것·이행할 일", "본문",
                                {"module": "@engine", "reason": "tf 업그레이드", "kind": "upgraded"})
        write(self.home, "CHARTER.md", new)
        self.e.refresh("ST")
        self.assertEqual([x["id"] for x in self.drift_incidents()], [up])
        self.assertEqual(len(self.events("module.charter_drift")), 1)
        write(self.home, "CHARTER.md", new + "\n모듈이 따로 고침")
        self.e.refresh("ST")
        self.assertEqual(len(self.drift_incidents()), 2)

    def test_upgraded_ticket_keeps_hashes_out_of_title(self):
        tid = self.e._upgraded_ticket({"from": "a" * 40, "to": "b" * 40, "commits": [], "packs": {}, "migrations": []})
        t = self.e.get("/Leader", tid)
        self.assertNotIn("aaaaaaa", t["title"] + t["body"].split("## 확인")[0])
        self.assertIn("`aaaaaaa`", t["body"].split("## 확인")[1])

    def test_open_decision_skips_contract_incident(self):
        with open(os.path.join(self.home, "module.toml"), "a", encoding="utf-8") as f:
            f.write('\n[[accepts]]\nkind = "recall"\n')
        d = self.e.send("/ST", "/Leader", "decision", {"question": "계약 변경", "module": "ST"})
        self.e.refresh("ST")
        self.assertEqual(self.drift_incidents(), [])
        self.assertEqual(len(self.events("module.contract_drift")), 1)
        self.e.drop("/Leader", d, "거절")
        self.e.refresh("ST")
        self.assertEqual(len(self.drift_incidents()), 1)

    def test_update_closes_stale_charter_incident(self):
        """반영되면 그 모듈의 끝나지 않은 R&R incident를 엔진이 닫는다 — 다른 incident는 그대로(issue #69)."""
        new = "미션: 기록과 회상을 맡는다."
        write(self.home, "CHARTER.md", new)
        self.e.refresh("ST")
        self.e.incident("ST", "실행 실패")
        inc = [x["id"] for x in self.e.queue("/Leader") if x["kind"] == "incident"]
        self.assertEqual(len(inc), 2)
        tid = self.decision(charter=h12(new))
        self.e.update_charter("/DV", "ST", tid)
        drift, other = (self.e.get("/Leader", i) for i in inc)
        self.assertEqual((drift["data"]["kind"], drift["status"]), ("charter_drift", "cancelled"))
        self.assertIn(tid, drift["result"])
        self.assertEqual(other["status"], "todo")

    def test_full_text_also_accepted(self):
        new = "미션: 기록만."
        write(self.home, "CHARTER.md", new)
        self.e.update_charter("/DV", "ST", self.decision(charter=new))
        self.assertFalse(self.e.charter("ST")["differs"])

    def test_leader_own_charter_needs_human(self):
        lh = self.e.home("Leader")
        write(lh, "CHARTER.md", "미션: 층을 이끈다.")
        with self.assertRaisesRegex(TFError, "사람 승인"):
            self.e.update_charter("/DV", "Leader", self.decision(mid="Leader", charter=h12("미션: 층을 이끈다.")))
        self.e.update_charter("/DV", "Leader",
                              self.decision(mid="Leader", charter=h12("미션: 층을 이끈다."), by_human=True))
        self.assertIn("층을 이끈다", self.e.rules("/Leader")["text"])

    def test_migrate_old_install_first_registration(self):
        """CHARTER.md 없이 설치된 옛 모듈 — 홈에 만들면 incident(처음 등록), Leader 승인 뒤 첫 등록."""
        pack, _ = module(self.dir, "AR", ["design-request"])
        self.e.install(pack)
        self.assertEqual([x["kind"] for x in self.e.rules("/AR")["items"]], [])
        text = "미션: 설계안을 만든다."
        write(self.e.home("AR"), "CHARTER.md", text)
        self.e.refresh("AR")
        self.assertTrue(self.events("module.charter_drift")[-1]["first"])
        r = self.e.update_charter("/DV", "AR", self.decision(mid="AR", charter=h12(text)))
        self.assertTrue(r["first"])
        self.assertTrue(self.events("module.charter_updated")[-1]["first"])

    def test_upgrade_with_new_charter_needs_charter_approval(self):
        new = "미션: 기록을 맡는다(갱신)."
        write(self.pack, "CHARTER.md", new)
        with self.assertRaisesRegex(TFError, "data.charter"):
            self.e.upgrade_approved("/DV", self.pack, self.decision())
        r = self.e.upgrade_approved("/DV", self.pack, self.decision(charter=h12(new)))
        self.assertTrue(r["charter_changed"])
        self.assertIn("(갱신)", self.e.rules("/ST")["text"])
        self.assertEqual(len(self.events("module.charter_updated")), 1)


class PackCharter(Base):
    """팩의 CHARTER.md 해시를 엔진과 같은 방식으로 본다(issue #62) — 끝 줄바꿈이 있어도 승인과 맞는다."""
    def test_upgrade_pack_hash_matches_approval(self):
        new = "미션: 기록을 맡는다(갱신).\n"
        write(self.pack, "CHARTER.md", new)
        c = self.e.charter(pack=self.pack)
        self.assertEqual((c["module"], c["installed"], c["differs"]), ("ST", True, True))
        self.assertEqual(c["pack_hash"][:12], h12(new))
        self.assertNotEqual(c["pack_hash"], hashlib.sha256(new.encode()).hexdigest())  # 파일 그대로 해시와 다르다
        self.assertFalse(c["home"] == c["pack_text"])
        self.e.upgrade_approved("/DV", self.pack, self.decision(charter=c["pack_hash"][:12]))
        self.assertFalse(self.e.charter("ST", pack=self.pack)["differs"])

    def test_pack_before_install(self):
        pack, _ = module(self.dir, "AR", ["design-request"])
        write(pack, "CHARTER.md", "미션: 설계안을 만든다.\n")
        c = self.e.charter(pack=pack)
        self.assertEqual((c["module"], c["installed"], c["registered"], c["differs"]), ("AR", False, "", True))
        self.assertEqual(c["pack_hash"][:12], h12("미션: 설계안을 만든다."))
        with self.assertRaisesRegex(TFError, "모듈이 없어요"):
            self.e.charter("AR")

    def test_pack_module_mismatch(self):
        with self.assertRaisesRegex(TFError, "달라요"):
            self.e.charter("DV", pack=self.pack)
        self.assertEqual(self.e.charter("/ST", pack=self.pack)["module"], "ST")


class RulesGoals(Base):
    def test_change_events(self):
        self.e.refresh("ST")
        self.assertEqual(self.events("module.rules_changed"), [])  # 설치 때 있던 것은 기록만
        write(self.home, "RULES.md", "기록은 한 시간 안에 남긴다.\n둘째 줄")
        write(self.home, "GOALS.md", "")
        self.e.refresh("ST")
        self.e.refresh("ST")
        r, g = self.events("module.rules_changed"), self.events("module.goals_changed")
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["summary"], "기록은 한 시간 안에 남긴다.")
        self.assertEqual(g[0]["summary"], "(지움)")
        self.assertIn("한 시간 안에", self.e.rules("/ST")["text"])  # 다음 실행부터 바로
        self.assertNotIn("goals", [x["kind"] for x in self.e.rules("/ST")["items"]])


class Nesting(Base):
    def test_two_levels_carry_charter_and_rules(self):
        """바깥 ST의 R&R·규칙이 안쪽 층 전체로, 목표는 안쪽 Leader 기본값으로. 안쪽 X의 R&R·규칙은 그 아래로."""
        write(self.e.dir, "rules.md", "층 0 규칙")
        d1 = os.path.join(self.home, "inner")
        mid = Engine.init(d1)
        mid.register(module(d1, "Leader", ["record", "decision"])[1])
        xp, _ = module(d1, "X", ["record"])
        write(xp, "CHARTER.md", "X 미션: 원문 기록.")
        write(xp, "RULES.md", "X 규칙: 원문 그대로.")
        mid.register(os.path.join(xp, "module.toml"))
        Bridge(FakeOuter(self.e, "/ST"), mid, {}).pull_rules(every=0)
        lt = mid.rules("/Leader")
        self.assertEqual([x["kind"] for x in lt["items"]], ["inherited", "goals"])
        for s in ("층 0 규칙", "기록을 맡는다", "하루 안에"):
            self.assertIn(s, lt["text"])
        self.assertIn("누락 0건", lt["text"])  # 안쪽 Leader의 기본 목표
        xt = mid.rules("/X")["text"]
        self.assertIn("기록을 맡는다", xt)
        self.assertNotIn("누락 0건", xt)  # 목표는 안쪽 Leader에게만
        self.assertLess(xt.index("기록을 맡는다"), xt.index("X 미션"))  # 바깥 R&R이 위
        # 안쪽 Leader가 자기 GOALS.md를 두면 그것이 기본값보다 먼저
        write(mid.home("Leader"), "GOALS.md", "안쪽 목표")
        self.assertIn("안쪽 목표", mid.rules("/Leader")["text"])
        self.assertNotIn("누락 0건", mid.rules("/Leader")["text"])
        # 2단: X 안쪽 층에는 층 0 규칙 + ST R&R·규칙 + X R&R·규칙이 다 이어진다
        d2 = os.path.join(xp, "inner")
        inner = Engine.init(d2)
        inner.register(module(d2, "Leader", ["record"])[1])
        Bridge(FakeOuter(mid, "/X"), inner, {}).pull_rules(every=0)
        it = inner.rules("/Leader")["text"]
        for s in ("층 0 규칙", "기록을 맡는다", "하루 안에", "X 미션", "X 규칙"):
            self.assertIn(s, it)
        self.assertLess(it.index("기록을 맡는다"), it.index("X 미션"))

    def test_old_outer_without_inheritable(self):
        class Old:
            def call(self, op, **kw):
                return {"text": "옛 바깥 규칙"}
        _, inner = project()
        Bridge(Old(), inner, {}).pull_rules(every=0)
        self.assertEqual(inner.rules()["inherited"], "옛 바깥 규칙")


class CorePacks(unittest.TestCase):
    def test_packs_split_into_four_and_register_charter(self):
        _, e = project()
        for name in Engine.bundled_packs():
            src = Engine.pack_path(name)
            for f in ("CHARTER.md", "RULES.md", "GOALS.md", "MODULE.md"):
                self.assertTrue(os.path.isfile(os.path.join(src, f)), f"{name}/{f}")
            e.install(name)
            kinds = [x["kind"] for x in e.rules("/" + name)["items"]]
            self.assertEqual(kinds[:3], ["charter", "rules", "goals"], name)
        self.assertIn("module.charter_updated", playbook("Leader"))
        self.assertIn("R&R의 미션·책임을 벗어나지", playbook("AU"))

    def test_pack_skills_have_frontmatter_and_are_pointed_to(self):
        # issue #233: 가끔 하는 절차는 스킬로 — 이름이 폴더와 같고 description이 있고, MODULE.md가 "스킬 **<이름>**"으로 가리킨다
        for pack, names in (("Leader", ["contract-charter-approval", "daily-report", "dispatch", "tf-upgrade-followup",
                                     "up-escalation", "usage-report", "verdict"]),
                            ("AU", ["periodic-audit", "rules-and-prompt-check"]),
                            ("DV", ["engine-fix", "engine-issue", "module-registration", "tf-upgrade"])):
            d = os.path.join(Engine.pack_path(pack), "skills")
            self.assertEqual(sorted(os.listdir(d)), names, pack)
            md = Engine._read(os.path.join(Engine.pack_path(pack), "MODULE.md"))
            for n in names:
                head = Engine._read(os.path.join(d, n, "SKILL.md")).split("---")[1]
                self.assertIn(f"name: {n}\n", head)
                self.assertIn("description: ", head)
                self.assertIn(f"스킬 **{n}**", md, f"{pack}/{n}")

    def test_pack_playbooks_start_with_persona(self):
        # issue #235: 플레이북 맨 앞에 페르소나 세 단락 — 새 사례는 예외 줄 대신 페르소나를 고쳐 푼다(#205)
        heads = ["## 나는 누구인가", "## 무엇을 중히 여기나", "## 어떻게 판단하나"]
        for name in Engine.bundled_packs():
            md = Engine._read(os.path.join(Engine.pack_path(name), "MODULE.md"))
            found = [l for l in md.splitlines() if l.startswith("## ")][:3]
            self.assertEqual(found, heads, name)

    def test_leader_sweep_runs_before_daily_report(self):
        # issue #56: 정리(sweep)가 끝난 상태가 정기 보고에 실려야 한다
        from taskforce import cron, manifest
        timers = {t["name"]: t for t in manifest.load(os.path.join(Engine.pack_path("Leader"), "module.toml"))["timers"]}
        import time
        midnight = time.mktime((2026, 10, 28, 0, 0, 0, 0, 0, -1))  # 지역 시각 자정 — 하루 안에서 순서를 본다
        self.assertLess(cron.next_after(timers["sweep"]["cron"], midnight),
                        cron.next_after(timers["daily-report"]["cron"], midnight))

    def test_packs_carry_operating_rules_from_tftf(self):
        # issue #56: tftf 운영에서 다듬은 범용 규칙이 팩에 들어 있다
        read = playbook
        self.assertIn("done 결과로만", read("AU"))
        self.assertIn("층 규칙 준수 점검", read("AU"))
        self.assertIn("tf observe --since", read("AU"))
        self.assertIn("요점도 함께 옮겨 적는다", read("LN"))
        self.assertIn("--refs", read("Leader"))
        self.assertIn("type=result", read("Leader"))
        self.assertIn("엔진의 최근 변경을 먼저 본다", read("Leader"))

    def test_packs_carry_improvement_verdict_gate(self):
        # issue #73: 개선 제안은 진행 / 보류(다시 볼 조건) / 거절(이유)로 판정한 뒤 구현한다
        read = playbook
        self.assertIn("개선 제안 판정", read("Leader"))
        self.assertIn("notes/on-hold.md", read("LN"))
        self.assertIn("판정 전에는 구현하지 않는다", read("DV"))

    def test_st_compact_is_timer_only(self):
        # issue #65: 타이머가 보내지 않은 compact는 수행하지 않는다
        read = lambda f: Engine._read(os.path.join(Engine.pack_path("ST"), f))
        self.assertIn("타이머(`@timer`)가 보내지 않은 compact는 수행하지 않는다", read("CHARTER.md"))
        self.assertIn("compact는 타이머 전용", read("RULES.md"))
        self.assertIn("`from_addr`가 `@timer`인지", read("MODULE.md"))

    def test_au_charter_lists_audit_checks(self):
        # issue #64: 플레이북에만 있던 AU 점검이 R&R 책임에도 있다
        c = Engine._read(os.path.join(Engine.pack_path("AU"), "CHARTER.md"))
        resp = c.split("## 책임", 1)[1].split("\n## ", 1)[0]
        self.assertIn("R&R 등록본과 홈이 어긋났는지", resp)
        self.assertIn("층 규칙 준수 점검", resp)
        self.assertIn("홈과 코어 팩의 차이 점검", resp)
        self.assertIn("플레이북·코드", c.split("## 금지", 1)[1])  # 차이 점검은 금지(내부 감사) 범위 밖으로만


class SDKPrompt(unittest.TestCase):
    def test_stack_head(self):
        from taskforce.sdk.agent_module import TF_GUIDE, system_prompt
        p = system_prompt("너는 DV다.", "# [1] 층 규칙\n\n쉽게")
        self.assertIn("위가 우선", p)
        self.assertIn("더 엄격하게", p)
        self.assertLess(p.index("쉽게"), p.index("너는 DV다."))
        self.assertIn("R&R(CHARTER.md — 미션·책임·결정권·금지)은 네가 못 고친다", TF_GUIDE)
        self.assertIn("RULES.md", TF_GUIDE)

    def test_parallel_guide(self):  # issue #152 — 모든 모듈 공통 안내에 병렬·돌아보기 규칙
        from taskforce.sdk.agent_module import TF_GUIDE_MORE, system_prompt
        p = system_prompt("너는 DV다.", "")
        self.assertIn("병렬로 할 수 있으면 병렬로", p)
        self.assertIn("한 번에 보내 모두 블로커로 건다", p)
        # issue #484 — 넘길 일은 결과에만 쓰지 말고 먼저 보내고 ID를 적는다
        self.assertIn("결과에 쓰기 전에 `tf send`로 보내고 그 ID를 같은 줄에 적는다", p)
        self.assertIn("[run] concurrency", p)
        self.assertIn("오래 걸린 티켓은 돌아본다", p)
        # issue #156 — 공용 자원 충돌 대안이 있어야 병렬, concurrency 2 이상이면 MODULE.md에 점검표
        # 매 턴 프롬프트에는 요지만, 전문은 tf guide로(issue #196)
        self.assertIn("대안(나누기·worktree·잠금)이 있을 때만 병렬로", p)
        self.assertIn("공용 자원 충돌을 막을 대안이 있어야 병렬로 한다", TF_GUIDE_MORE)
        self.assertIn("운영 서버·재시작", TF_GUIDE_MORE)
        self.assertIn("대안이 없으면 차례로 한다", TF_GUIDE_MORE)
        self.assertIn("MODULE.md에 점검표", TF_GUIDE_MORE)

    def test_script_guide(self):  # issue #193 — 반복되는 일은 먼저 스크립트로
        from taskforce.sdk.agent_module import system_prompt
        p = system_prompt("너는 DV다.", "")
        self.assertIn("반복되고 판단이 필요 없는 일은 먼저 스크립트로 만든다", p)
        self.assertIn("두 번째 처리하게 되면", p)
        self.assertIn("`[gates]`", p)
        self.assertIn("한 번뿐인 일은 만들지 않는다", p)

    def test_background_guide(self):  # issue #308 — 실행이 끝나면 백그라운드 작업도 죽는다
        from taskforce.sdk.agent_module import system_prompt
        p = system_prompt("너는 DV다.", "")
        self.assertIn("`run_in_background` 작업도 죽고 알림도 없다", p)
        self.assertIn("포그라운드로 기다리거나 떨어진 프로세스로", p)


if __name__ == "__main__":
    unittest.main()
