"""대시보드 하위 경로·허브(issue #49) — 로그인 없이는 막힘, 로그인 후 전달, CSRF 없는 POST 거절, 하위 경로의 링크·API,
비밀번호 없으면 127.0.0.1만, 로그인 실패 막기, Cloudflare Access, 허브 경유 기록, 설정 명령."""
import http.client
import io
import json
import os
import re
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest import mock
from urllib.parse import urlencode

from taskforce import hub
from taskforce.cli import engine_main
from taskforce.dashboard import Dashboard

from helpers import module, project


def call(port, method, path, data=None, headers=None, form=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = dict(headers or {})
    body = None
    if form is not None:
        body = urlencode(form).encode()
        h.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    j = json.loads(raw) if r.getheader("Content-Type", "").startswith("application/json") else raw
    return r.status, j, r


def start(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class DashboardSubPath(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.d = Dashboard(self.e, port=0, base_path="/tftf/", allow_hosts=["tf.example.com"], events_wait=0.2)
        self.port = start(self.d)

    def tearDown(self):
        self.d.shutdown()
        self.d.server_close()

    def test_base_path(self):
        self.assertEqual(self.d.url, f"http://127.0.0.1:{self.port}/tftf/")
        st, page, _ = call(self.port, "GET", "/tftf/")
        self.assertEqual(st, 200)
        self.assertIn(b'const B="/tftf";', page)
        self.assertNotIn(b"fetch('/api", page)  # API 주소는 모두 B 아래
        self.assertEqual(call(self.port, "GET", "/tftf/api/board")[0], 200)
        self.assertEqual(call(self.port, "GET", "/api/board")[0], 200)  # 접두어를 떼고 넘기는 앞단도 된다
        st, s, _ = call(self.port, "GET", "/tftf/api/summary")
        self.assertEqual((s["inbox"], s["doing"]), (0, 0))

    def test_forwarded_prefix_and_allow_host(self):
        st, page, _ = call(self.port, "GET", "/", headers={"X-Forwarded-Prefix": "/biz"})
        self.assertIn(b'const B="/biz";', page)
        st, page, _ = call(self.port, "GET", "/", headers={"X-Forwarded-Prefix": "/x\"<script>"})
        self.assertIn(b'const B="/tftf";', page)  # 이상한 접두어는 무시
        self.assertEqual(call(self.port, "GET", "/api/board", headers={"Host": "tf.example.com"})[0], 200)
        self.assertEqual(call(self.port, "GET", "/api/board", headers={"Host": "evil.example"})[0], 403)
        with self.assertRaises(ValueError):
            Dashboard(self.e, port=0, base_path="/a b")

    def test_events_long_poll(self):
        st, r, _ = call(self.port, "GET", "/tftf/api/events")
        seq = r["seq"]
        tid = self.e.send("@outer", "/Leader", "directive", {"text": "x"})
        st, r, _ = call(self.port, "GET", f"/tftf/api/events?since={seq}")
        self.assertEqual(st, 200)
        self.assertIn(tid, [ev.get("ticket") for ev in r["events"]])
        self.assertEqual(call(self.port, "GET", "/tftf/api/events?since=x")[0], 400)

    def test_mobile_layout(self):
        page = call(self.port, "GET", "/tftf/")[1].decode()
        self.assertIn("@media (max-width:640px)", page)
        self.assertIn("min-height:44px", page)
        self.assertNotIn("<table", page)  # 표 대신 격자 → 좁으면 카드
        self.assertLess(page.index('id="inbox"'), page.index('id="board"'))
        self.assertLess(page.index('id="doing"'), page.index('id="d-text"'))


class HubTest(unittest.TestCase):
    PW = "correct horse battery"

    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.e.register(module(self.dir, "DV", ["ops"])[1])
        self.d = Dashboard(self.e, port=0, events_wait=0.2)
        self.dport = start(self.d)
        self.cfg = os.path.join(tempfile.mkdtemp(), "hub.toml")
        hub.set_password(self.PW, self.cfg)
        hub.add("tftf", f"http://127.0.0.1:{self.dport}", self.cfg)
        hub.add("gone", "http://127.0.0.1:9", self.cfg)
        self.h = hub.Hub(self.cfg, port=0)
        self.port = start(self.h)

    def tearDown(self):
        for s in (self.h, self.d):
            s.shutdown()
            s.server_close()

    def login(self, pw=None, headers=None):
        st, body, r = call(self.port, "POST", "/login", form={"password": pw or self.PW, "next": "/tftf/"}, headers=headers)
        cookies = dict(re.match(r"([^=]+)=([^;]*)", c).groups() for c in r.headers.get_all("Set-Cookie") or [])
        return st, r, cookies

    def get(self, path, ck, **kw):
        return call(self.port, "GET", path, headers={"Cookie": f"tf_hub={ck['tf_hub']}", **kw.pop("headers", {})}, **kw)

    def post(self, path, ck, data, csrf=True):
        h = {"Cookie": f"tf_hub={ck['tf_hub']}; tf_csrf={ck['tf_csrf']}", "X-Taskforce": "dashboard"}
        if csrf:
            h["X-CSRF-Token"] = ck["tf_csrf"]
        return call(self.port, "POST", path, data, headers=h)

    def test_requires_login(self):
        st, _, r = call(self.port, "GET", "/")
        self.assertEqual((st, r.getheader("Location")), (303, "/login?next=%2F"))
        self.assertEqual(call(self.port, "GET", "/tftf/")[0], 303)
        self.assertEqual(call(self.port, "GET", "/tftf/api/board")[0], 401)
        self.assertEqual(call(self.port, "GET", "/api/instances")[0], 401)
        self.assertEqual(call(self.port, "POST", "/tftf/api/send", {"text": "x"}, {"X-Taskforce": "dashboard"})[0], 401)
        self.assertEqual(call(self.port, "GET", "/tftf/", headers={"Cookie": "tf_hub=forged"})[0], 303)
        self.assertEqual(self.e.queue("/Leader"), [])
        st, page, _ = call(self.port, "GET", "/login")
        self.assertIn(b'type="password"', page)

    def test_login_and_forward(self):
        st, r, ck = self.login()
        self.assertEqual((st, r.getheader("Location")), (303, "/tftf/"))
        sc = r.headers.get_all("Set-Cookie")
        self.assertTrue(any("tf_hub=" in c and "HttpOnly" in c and "SameSite=Strict" in c for c in sc))
        self.assertFalse(any("Secure" in c for c in sc))  # http://127.0.0.1 — 브라우저가 받을 수 있게
        st, page, _ = self.get("/", ck)
        self.assertIn(b"tftf", page)
        self.assertIn("응답 없음".encode(), page)  # gone
        q = self.e.send("/Leader", "@up", "decision", {"question": "Q?"})
        st, inst, _ = self.get("/api/instances", ck)
        by = {i["name"]: i for i in inst}
        self.assertEqual((by["tftf"]["alive"], by["tftf"]["inbox"], by["gone"]["alive"]), (True, 1, False))
        self.assertEqual(self.get("/tftf", ck)[2].getheader("Location"), "/tftf/")
        st, page, _ = self.get("/tftf/", ck)
        self.assertIn(b'const B="/tftf";', page)
        st, b, _ = self.get("/tftf/api/board", ck)
        self.assertEqual([t["id"] for t in b["inbox"]], [q])
        st, ev, _ = self.get("/tftf/api/events", ck)
        self.assertIn("seq", ev)
        self.assertEqual(self.get("/gone/api/board", ck)[0], 502)
        self.assertEqual(self.get("/nope/", ck)[0], 404)

    def test_csrf_and_via_hub(self):
        _, _, ck = self.login()
        st, r, _ = self.post("/tftf/api/send", ck, {"text": "시장 조사"}, csrf=False)
        self.assertEqual(st, 403)
        self.assertEqual(self.e.queue("/Leader"), [])
        ck2 = dict(ck, tf_csrf="wrong")
        self.assertEqual(self.post("/tftf/api/send", ck2, {"text": "x"})[0], 403)
        seq = self.e.last_seq()
        st, r, _ = self.post("/tftf/api/send", ck, {"text": "시장 조사"})
        self.assertEqual(st, 200)
        t = self.e.get("@outer", r["id"])
        self.assertEqual((t["from_addr"], t["to_addr"]), ("@outer", "/Leader"))
        self.assertTrue(any("허브 경유" in x["text"] for x in t["thread"]))
        evs = [ev for ev in self.e.events_after(seq) if ev["type"] == "human.via_hub"]
        self.assertEqual((evs[0]["action"], evs[0]["ticket"], evs[0]["user"]), ("send", r["id"], "password"))
        st, p, _ = self.post("/tftf/api/pause", ck, {"module": "/DV"})
        self.assertEqual((st, self.e.paused("DV")["by"]), (200, "@outer"))
        # 로그아웃하면 세션이 끝난다
        st, _, r = call(self.port, "POST", "/logout", form={"csrf": ck["tf_csrf"]}, headers={"Cookie": f"tf_hub={ck['tf_hub']}"})
        self.assertEqual(st, 303)
        self.assertEqual(self.get("/", ck)[0], 303)

    def test_login_rate_limit(self):
        for _ in range(hub.FAIL_PER_CLIENT):
            self.assertEqual(self.login("wrong-password")[0], 401)
        st, _, ck = self.login()
        self.assertEqual(st, 429)  # 맞는 비밀번호도 잠시 막힘
        self.assertNotIn("tf_hub", ck)
        self.h.clock = lambda: __import__("time").time() + hub.BLOCK_FOR + 1
        self.assertEqual(self.login()[0], 303)

    def test_login_origin_and_next(self):
        st, _, _ = self.login(headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _, r = call(self.port, "POST", "/login", form={"password": self.PW, "next": "//evil.example/"})
        self.assertEqual(r.getheader("Location"), "/")

    def test_secure_cookie_outside(self):
        _, r, _ = self.login(headers={"Host": "tf.example.com", "X-Forwarded-Proto": "https"})
        self.assertTrue(all("Secure" in c for c in r.headers.get_all("Set-Cookie")))

    def test_config_file_has_hash_only(self):
        with open(self.cfg, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn(self.PW, text)
        self.assertIn("pbkdf2_sha256$", text)
        self.assertEqual(os.stat(self.cfg).st_mode & 0o777, 0o600)


class HubCloudflare(unittest.TestCase):
    def test_cf_access_email(self):
        dir_, e = project()
        e.register(module(dir_, "Leader", ["directive"])[1])
        d = Dashboard(e, port=0)
        dport = start(d)
        cfg = os.path.join(tempfile.mkdtemp(), "hub.toml")
        hub.add("tftf", f"http://127.0.0.1:{dport}", cfg)
        hub.cf_email("add", "Me@Example.com", cfg)
        h = hub.Hub(cfg, port=0)  # 비밀번호 없이 Cloudflare Access만 — 127.0.0.1이라 된다
        port = start(h)
        try:
            self.assertEqual(call(port, "GET", "/tftf/api/board")[0], 401)
            bad = {"Cf-Access-Authenticated-User-Email": "other@example.com"}
            self.assertEqual(call(port, "GET", "/tftf/api/board", headers=bad)[0], 401)
            ok = {"Cf-Access-Authenticated-User-Email": "me@example.com"}
            st, _, r = call(port, "GET", "/tftf/api/board", headers=ok)
            self.assertEqual(st, 200)
            ck = dict(re.match(r"([^=]+)=([^;]*)", c).groups() for c in r.headers.get_all("Set-Cookie"))
            st, res, _ = call(port, "POST", "/tftf/api/send", {"text": "x"},
                              {**ok, "X-Taskforce": "dashboard", "X-CSRF-Token": ck["tf_csrf"],
                               "Cookie": f"tf_hub={ck['tf_hub']}"})
            self.assertEqual(st, 200)
            self.assertTrue(any("me@example.com" in x["text"] for x in e.get("@outer", res["id"])["thread"]))
        finally:
            for s in (h, d):
                s.shutdown()
                s.server_close()


class HubSafety(unittest.TestCase):
    def test_bind_rules(self):
        cfg = os.path.join(tempfile.mkdtemp(), "hub.toml")
        with self.assertRaises(hub.HubError):  # 로그인 수단 없음
            hub.Hub(cfg, port=0)
        hub.cf_email("add", "me@example.com", cfg)
        with self.assertRaises(hub.HubError):  # 비밀번호 없으면 127.0.0.1만
            hub.Hub(cfg, host="0.0.0.0", port=0)
        hub.Hub(cfg, port=0).server_close()
        hub.set_password("12345678", cfg)
        hub.Hub(cfg, host="0.0.0.0", port=0).server_close()
        with self.assertRaises(hub.HubError):
            hub.set_password("short", cfg)

    def test_cli(self):
        cfg = os.path.join(tempfile.mkdtemp(), "hub.toml")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(engine_main(["hub", "--config", cfg, "add", "tftf", "--url", "http://127.0.0.1:8787/"]), 0)
            self.assertEqual(engine_main(["hub", "--config", cfg, "add", "login", "--url", "http://127.0.0.1:1"]), 2)
            self.assertEqual(engine_main(["hub", "--config", cfg, "add", "x", "--url", "https://a.example"]), 2)
            with mock.patch("sys.stdin", io.StringIO("long-enough-pw\n")):
                self.assertEqual(engine_main(["hub", "--config", cfg, "passwd", "--stdin"]), 0)
        out = io.StringIO()
        with redirect_stdout(out):
            engine_main(["hub", "--config", cfg, "list"])
        d = json.loads(out.getvalue())
        self.assertEqual((d["password"], d["instances"]), (True, {"tftf": "http://127.0.0.1:8787"}))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(engine_main(["hub", "--config", cfg, "remove", "tftf"]), 0)
            self.assertEqual(engine_main(["hub", "--config", cfg, "remove", "tftf"]), 2)
        self.assertEqual(hub.load(cfg)["instances"], {})


if __name__ == "__main__":
    unittest.main()
