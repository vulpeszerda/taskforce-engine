"""issue #306 — 티켓 보기(take·get)에 같은 trace·같은 tf issue로 이어진 열린 티켓 목록(related)을 싣는다(내용은 빼고)."""
import unittest

from helpers import module, project


class Related(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        for mid, acc in (("Leader", ["directive", "decision"]), ("DV", ["build", "ops", "engine-fix"]),
                         ("LN", ["signal"])):
            self.e.register(module(self.dir, mid, acc)[1])

    def send(self, to, kind, title, **kw):
        kw.setdefault("body", "본문")
        return self.e.send("/Leader", to, kind, title=title, **kw)

    def ids(self, t):
        return [r["id"] for r in t["related"]]

    def test_same_trace(self):
        a = self.send("/DV", "ops", "가", body="비밀 내용", trace="L:LEADER-1")
        b = self.send("/LN", "signal", "나", trace="L:LEADER-1")
        self.send("/DV", "ops", "다")  # 다른 trace
        t = self.e.take("/DV", a)
        self.assertEqual(self.ids(t), [b])
        self.assertEqual(set(t["related"][0]), {"id", "from_addr", "to_addr", "kind", "title", "status"})
        # 볼 권한이 없는 LN도 자기 티켓 보기에서 a의 존재는 안다 — body는 없다
        self.assertEqual(self.e.get("/LN", b)["related"],
                         [{"id": a, "from_addr": "/Leader", "to_addr": "/DV", "kind": "ops", "title": "가",
                           "status": "doing"}])

    def test_same_issue_across_traces(self):
        fix = self.send("/DV", "engine-fix", "답글 놓침 고치기", data={"issue": 303})
        sig = self.send("/LN", "signal", "답글 놓침 임시 대책(tf issue #303)")
        self.send("/LN", "signal", "다른 일(tf issue #30)")
        self.assertEqual(self.ids(self.e.get("/LN", sig)), [fix])
        self.assertEqual(self.ids(self.e.get("/Leader", fix)), [sig])

    def test_closed_not_listed(self):
        a = self.send("/DV", "ops", "가", trace="L:LEADER-1")
        b = self.send("/DV", "ops", "나", trace="L:LEADER-1")
        self.e.take("/DV", b)
        self.e.done("/DV", b, "끝")
        self.assertEqual(self.e.get("/Leader", a)["related"], [])


if __name__ == "__main__":
    unittest.main()
