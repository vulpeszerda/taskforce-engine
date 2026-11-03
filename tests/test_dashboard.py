"""티켓 대시보드(issue #39) — 목록·상세 조회, 답하면 블로커가 풀림, 지시 보내기, 멈춤·재개, 127.0.0.1 바인딩."""
import http.client
import json
import threading
import unittest

from taskforce.dashboard import Dashboard

from helpers import module, project


class DashboardAPI(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "AU", ["audit-request"])[1])
        self.e.register(module(self.dir, "DV", ["ops"])[1])
        self.d = Dashboard(self.e, port=0)
        threading.Thread(target=self.d.serve_forever, daemon=True).start()
        self.port = self.d.server_address[1]

    def tearDown(self):
        self.d.shutdown()
        self.d.server_close()

    def call(self, method, path, data=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json", "X-Taskforce": "dashboard"} if method == "POST" else {}
        h.update(headers or {})
        c.request(method, path, body=json.dumps(data).encode() if data is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, (json.loads(raw) if r.getheader("Content-Type", "").startswith("application/json") else raw)

    def test_binds_loopback(self):
        self.assertEqual(self.d.server_address[0], "127.0.0.1")
        self.assertEqual(self.d.url, f"http://127.0.0.1:{self.port}/")
        st, page = self.call("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("taskforce 대시보드".encode(), page)

    def test_board_and_detail(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사해 줘"})
        self.e.take("/Leader", a)
        self.e.progress("/Leader", a, "자료 모으는 중")
        o = self.e.send("/Leader", "/DV", "ops", {"action": "조사"}, blocks=a)
        self.e.take("/DV", o)
        b = self.e.send("/DV", "/AU", "audit-request", {}, blocks=o)  # o는 막힘, b는 todo
        self.e.take("/AU", b)
        self.e.done("/AU", b, "끝")  # 막힘이 풀려 o는 다시 todo
        st, d = self.call("GET", "/api/board")
        self.assertEqual(st, 200)
        mods = {m["address"]: m for m in d["modules"]}
        self.assertEqual([t["id"] for t in mods["/DV"]["todo"]], [o])
        self.assertEqual([t["id"] for t in mods["/AU"]["closed"]], [b])
        self.assertEqual([t["id"] for t in mods["/Leader"]["blocked"]], [a])
        self.assertEqual(mods["/Leader"]["blocked"][0]["blocked_by"], [o])
        self.assertEqual(d["mine"][0]["title"], "조사해 줘")
        # 흐름(trace) 수를 show 없이 셀 수 있게 보드 행에 trace가 있다(issue #265)
        self.assertEqual(mods["/DV"]["todo"][0]["trace"], self.e.store.ticket(o)["trace"])
        self.assertEqual(len({t["trace"] for m in mods.values() for t in m["todo"] + m["blocked"]}), 1)
        st, t = self.call("GET", f"/api/ticket/{a}")
        self.assertEqual(st, 200)
        self.assertIn("progress", [x["type"] for x in t["log"]])
        self.assertEqual(self.call("GET", "/api/ticket/X-999")[0], 400)
        # doing 티켓의 진행 한 줄이 보드에 보인다
        self.e.take("/DV", o)
        self.e.progress("/DV", o, "로그 읽는 중")
        mods = {m["address"]: m for m in self.call("GET", "/api/board")[1]["modules"]}
        self.assertEqual(mods["/DV"]["doing"][0]["progress"], "로그 읽는 중")

    def test_answer_unblocks(self):
        a = self.e.send("@outer", "/Leader", "directive", {"text": "조사해 줘"})
        self.e.take("/Leader", a)
        q = self.e.send("/Leader", "@up", "decision", {"question": "Q?", "recommendation": "R"}, blocks=a)
        st, d = self.call("GET", "/api/board")
        self.assertEqual([(t["id"], t["choices"][0]) for t in d["inbox"]], [(q, "채택")])
        st, r = self.call("POST", "/api/answer", {"id": q, "choice": "확인"})  # 결정에는 결정 선택지만
        self.assertEqual(st, 400)
        st, r = self.call("POST", "/api/answer", {"id": q, "choice": "보류", "note": "생각 중"})
        self.assertEqual((st, self.e.store.ticket(q)["status"]), (200, "todo"))
        st, r = self.call("POST", "/api/answer", {"id": q, "choice": "채택", "note": "좋아요"})
        self.assertEqual(st, 200)
        self.assertEqual(self.e.store.ticket(q)["result"], "채택 — 좋아요")
        self.assertEqual(self.e.next("/Leader")["id"], a)  # 블로커가 풀림
        self.assertEqual(self.call("POST", "/api/answer", {"id": q, "choice": "채택"})[0], 400)  # 이미 done
        self.assertEqual(self.call("POST", "/api/answer", {"id": a, "choice": "채택"})[0], 400)  # 사람에게 온 게 아님

    def test_answer_option(self):  # issue #131 — decision의 data.options가 inbox choices가 된다
        q = self.e.send("/Leader", "@up", "decision", {"question": "Q?", "recommendation": "A", "reasons": "W",
                                                        "options": [{"id": "A", "label": "작게", "recommended": True},
                                                                    {"id": "B", "label": "크게"}]})
        d = self.call("GET", "/api/board")[1]
        self.assertEqual(d["inbox"][0]["choices"], ["A: 작게 (추천)", "B: 크게", "기각", "보류", "다른 방향"])
        self.assertEqual(self.call("POST", "/api/answer", {"id": q, "choice": "다른 방향"})[0], 400)  # 코멘트 필수
        st, r = self.call("POST", "/api/answer", {"id": q, "choice": "A: 작게 (추천)"})
        self.assertEqual((st, r["choice"], self.e.store.ticket(q)["result"]), (200, "A: 작게", "A: 작게"))

    def test_send_cancel_pause(self):
        st, r = self.call("POST", "/api/send", {"text": "시장 조사해 줘", "refs": [], "priority": "P1"})
        self.assertEqual(st, 200)
        t = self.e.store.ticket(r["id"])
        self.assertEqual((t["from_addr"], t["to_addr"], t["kind"], t["priority"]), ("@outer", "/Leader", "directive", "P1"))
        self.assertEqual(self.call("POST", "/api/send", {"text": " "})[0], 400)
        st, r2 = self.call("POST", "/api/cancel", {"id": r["id"], "reason": "필요 없어짐"})
        self.assertEqual((st, r2["status"]), (200, "cancelled"))
        x = self.e.send("/Leader", "/DV", "ops", {})
        self.assertEqual(self.call("POST", "/api/cancel", {"id": x})[0], 400)  # 남이 보낸 티켓은 못 취소
        st, p = self.call("POST", "/api/pause", {"module": "/DV", "reason": "점검"})
        self.assertEqual(st, 200)
        self.assertEqual(self.e.paused("DV")["by"], "@outer")
        mods = {m["address"]: m for m in self.call("GET", "/api/board")[1]["modules"]}
        self.assertEqual(mods["/DV"]["paused"]["reason"], "점검")
        self.assertIs(mods["/AU"]["paused"], False)
        self.assertEqual(self.call("POST", "/api/resume", {"module": "DV"})[0], 200)
        self.assertIsNone(self.e.paused("DV"))

    def test_rejects_foreign_requests(self):
        # 다른 사이트에서 브라우저로 보낸 요청(전용 헤더 없음)·다른 Host(DNS 리바인딩)는 거절
        self.assertEqual(self.call("POST", "/api/send", {"text": "x"}, {"X-Taskforce": ""})[0], 403)
        self.assertEqual(self.call("GET", "/api/board", headers={"Host": "evil.example:80"})[0], 403)
        self.assertEqual(self.call("POST", "/api/nope", {})[0], 404)
        self.assertEqual(self.e.queue("/Leader"), [])


if __name__ == "__main__":
    unittest.main()
