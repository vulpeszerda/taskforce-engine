"""층 규칙 (issue #21) — 사람이 쓴 rules.md를 모든 모듈에, 안쪽 층까지 전달한다."""
import os
import unittest

from taskforce.bridge import Bridge
from taskforce.core import Engine
from taskforce.sdk.agent_module import system_prompt

from helpers import project


def write(e, name, text):
    with open(os.path.join(e.dir, name), "w", encoding="utf-8") as f:
        f.write(text)


class Rules(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()

    def test_empty(self):
        self.assertEqual(self.e.rules()["text"], "")

    def test_local_and_inherited(self):
        write(self.e, "rules.md", "모르는 사람도 이해하게 쓴다.\n")
        self.assertIn("이 층의 규칙", self.e.rules()["text"])
        self.e.set_inherited_rules("# 이 층의 규칙\n\n바깥 규칙")
        t = self.e.rules()["text"]
        self.assertLess(t.index("바깥 규칙"), t.index("모르는 사람도"))  # 이어받은 규칙이 먼저
        self.assertIn("바꿀 수 없음", t)

    def test_set_inherited_only_when_changed(self):
        self.assertTrue(self.e.set_inherited_rules("A"))
        self.assertFalse(self.e.set_inherited_rules("A"))
        self.assertTrue(self.e.set_inherited_rules(""))
        self.assertEqual(self.e.rules()["inherited"], "")

    def test_gitignore_excludes_inherited(self):
        with open(os.path.join(self.e.dir, ".gitignore")) as f:
            self.assertIn("rules.inherited.md", f.read())


class FakeOuter:
    def __init__(self, engine):
        self.e = engine

    def call(self, op, **kw):
        assert op == "rules"
        return self.e.rules()


class Inherit(unittest.TestCase):
    def test_two_levels(self):
        _, outer = project()
        write(outer, "rules.md", "바깥 규칙")
        d1 = os.path.join(outer.project, "m1")
        mid = Engine.init(d1)
        write(mid, "rules.md", "가운데 규칙")
        Bridge(FakeOuter(outer), mid, {}).pull_rules(every=0)
        d2 = os.path.join(d1, "m2")
        inner = Engine.init(d2)
        Bridge(FakeOuter(mid), inner, {}).pull_rules(every=0)
        t = inner.rules()["text"]
        self.assertIn("바깥 규칙", t)
        self.assertIn("가운데 규칙", t)

    def test_rate_limited(self):
        _, outer = project()
        _, inner = project()
        b = Bridge(FakeOuter(outer), inner, {})
        b.pull_rules(every=60)
        write(outer, "rules.md", "새 규칙")
        b.pull_rules(every=60)
        self.assertEqual(inner.rules()["inherited"], "")
        b.pull_rules(every=0)
        self.assertIn("새 규칙", inner.rules()["inherited"])


class SDKPrompt(unittest.TestCase):
    def test_rules_first(self):
        p = system_prompt("너는 DV다.", "# 이 층의 규칙\n\n쉽게 쓴다.")
        self.assertLess(p.index("쉽게 쓴다"), p.index("너는 DV다"))
        self.assertIn("우선", p)

    def test_no_rules(self):
        p = system_prompt("너는 DV다.", "")
        self.assertTrue(p.startswith("너는 DV다."))

    def test_writing_guide_always(self):  # issue #106 — 층 규칙이 없어도 글쓰기 기준은 들어간다
        for rules in ("", "# 이 층의 규칙\n\n쉽게 쓴다."):
            p = system_prompt("너는 DV다.", rules)
            self.assertIn("티켓 글쓰기 기준", p)
            self.assertIn("## 확인", p)
            self.assertIn("실행을 마치며 쓰는 마지막 말", p)  # issue #474 — run.ended summary.note도 기준을 따른다


class DefaultRules(unittest.TestCase):  # issue #106
    def test_cli_init_writes_template(self):
        import tempfile
        from taskforce.cli import engine_main as main
        d = tempfile.mkdtemp()
        main(["init", d])
        e = Engine(d)
        self.assertIn("티켓 글쓰기 기준", e.rules()["text"])
        self.assertIn("실행을 마치며 쓰는 마지막 말", e.rules()["text"])  # issue #474
        self.assertIn("사람(@up)에게 가는 보고 형식", e.rules()["text"])  # issue #115
        write(e, "rules.md", "고쳐 쓴 규칙")
        main(["init", d])  # 다시 init해도 고친 것을 덮지 않는다
        self.assertIn("고쳐 쓴 규칙", e.rules()["text"])

    def test_engine_init_default_has_no_rules(self):  # 안쪽 층(bridge)은 바깥 규칙을 이어받으므로 틀을 만들지 않는다
        _, e = project()
        self.assertFalse(os.path.exists(os.path.join(e.dir, "rules.md")))


if __name__ == "__main__":
    unittest.main()
