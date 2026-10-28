"""사람에게 가는 HTML 보고서 공유(issue #102) — config share 명령으로 링크, 없으면 url=null,
사람 inbox에 첨부 목록, 대시보드·허브는 첨부 HTML을 sandbox로 연다, 코어 팩 규칙."""
import base64
import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from taskforce import cli, hub
from taskforce.core import Engine, TFError
from taskforce.writing import DEFAULT_RULES
from taskforce.dashboard import Dashboard

from helpers import module, project
from test_hub import call, start

HTML = b"<!DOCTYPE html><html><body><script>fetch('/api/send')</script><svg></svg></body></html>"


def set_share(d, line):
    p = os.path.join(d, ".taskforce", "config.toml")
    with open(p, "a") as f:
        f.write("\n" + line + "\n")
    return Engine(d)


def share_script(d, body):
    p = os.path.join(d, "share.sh")
    with open(p, "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    return p


class EngineShare(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.ref = self.e.attach_put("/Leader", HTML)

    def test_no_command_gives_no_url(self):
        self.assertEqual(self.e.share("/Leader", self.ref, "r.html"), {"ref": self.ref, "url": None})

    def test_command_gets_copy_and_returns_first_line(self):
        sh = share_script(self.dir, 'echo; echo "https://share.example/$(basename "$1")"; cat "$1" > "$1.seen"')
        e = set_share(self.dir, f'share = ["{sh}"]')
        r = e.share("/Leader", self.ref, "../../보고서.html")  # 경로는 떼고 이름만
        self.assertEqual(r["url"], "https://share.example/보고서.html")
        copy = os.path.join(self.dir, ".taskforce", "shared", self.ref[7:19], "보고서.html")
        with open(copy + ".seen", "rb") as f:
            self.assertEqual(f.read(), HTML)
        self.assertIn("attachment.shared", [x["type"] for x in e.observe("/Leader", None, 50, "attachment")])

    def test_failures(self):
        e = set_share(self.dir, f'share = ["{share_script(self.dir, "echo nope >&2; exit 3")}"]')
        with self.assertRaisesRegex(TFError, "종료 코드 3.*nope"):
            e.share("/Leader", self.ref)
        with self.assertRaisesRegex(TFError, "sha256"):
            e.share("/Leader", "/etc/hosts")  # 첨부 참조만 — 아무 파일이나 공유하지 못하게

    def test_bad_config(self):
        with self.assertRaisesRegex(TFError, "문자열 목록"):
            set_share(self.dir, 'share = "share-file"')


class FakeClient:
    def __init__(self, e, actor):
        self.e, self.actor = e, actor

    def call(self, op, **kw):
        if op == "attach_put":
            return self.e.attach_put(self.actor, base64.b64decode(kw["data"]), kw.get("name"))
        if op == "share":
            return self.e.share(self.actor, kw["ref"], kw.get("name"))
        raise AssertionError(op)


class CliShare(unittest.TestCase):
    def test_tf_share_uploads_then_shares(self):
        d, _ = project()
        e = set_share(d, f'share = ["{share_script(d, "echo https://s/$(basename $1)")}"]')
        p = os.path.join(tempfile.mkdtemp(), "r.html")
        with open(p, "wb") as f:
            f.write(HTML)
        with mock.patch.object(cli, "Client", lambda: FakeClient(e, "/Leader")), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.tf_main(["share", p]), 0)
        r = json.loads(out.getvalue())
        self.assertEqual(r, {"ref": "sha256:" + hashlib.sha256(HTML).hexdigest(), "url": "https://s/r.html"})


class HumanView(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.d = Dashboard(self.e, port=0, events_wait=0.2)
        self.port = start(self.d)
        self.html = self.e.attach_put("/Leader", HTML)
        self.bin = self.e.attach_put("/Leader", b"\x00raw")
        self.tid = self.e.send("/Leader", "@up", "report", {"summary": "한 줄"}, attachments=[self.html, self.bin])

    def tearDown(self):
        self.d.shutdown()
        self.d.server_close()

    def test_inbox_lists_attachments_and_opens_sandboxed(self):
        st, b, _ = call(self.port, "GET", "/api/board")
        self.assertEqual(b["inbox"][0]["attachments"], [self.html, self.bin])
        st, body, r = call(self.port, "GET", f"/api/attachment/{self.html}")
        self.assertEqual((st, body), (200, HTML))
        self.assertTrue(r.getheader("Content-Type").startswith("text/html"))
        self.assertEqual(r.getheader("Content-Security-Policy"), "sandbox")
        self.assertIsNone(r.getheader("Content-Disposition"))
        st, body, r = call(self.port, "GET", f"/api/attachment/{self.bin}")
        self.assertEqual((r.getheader("Content-Type"), r.getheader("Content-Disposition")),
                         ("application/octet-stream", "attachment"))
        self.assertEqual(call(self.port, "GET", "/api/attachment/sha256:" + "0" * 64)[0], 400)
        self.assertEqual(call(self.port, "GET", "/api/attachment/../config.toml")[0], 404)

    def test_hub_keeps_sandbox(self):
        cfg = os.path.join(tempfile.mkdtemp(), "hub.toml")
        hub.set_password("pw pw pw pw", cfg)
        hub.add("tftf", f"http://127.0.0.1:{self.port}", cfg)
        h = hub.Hub(cfg, port=0)
        hp = start(h)
        try:
            _, _, r = call(hp, "POST", "/login", form={"password": "pw pw pw pw", "next": "/tftf/"})
            ck = [c for c in r.headers.get_all("Set-Cookie") if c.startswith("tf_hub=")][0].split(";")[0]
            st, body, r = call(hp, "GET", f"/tftf/api/attachment/{self.html}", headers={"Cookie": ck})
            self.assertEqual((st, body, r.getheader("Content-Security-Policy")), (200, HTML, "sandbox"))
        finally:
            h.shutdown()
            h.server_close()


class PackRules(unittest.TestCase):
    def test_leader_and_au_use_html_and_share(self):
        # 형식 원본은 층 규칙 틀 한 곳, 코어 팩은 가리키기만 한다(issue #115)
        for s in ("tf share", "data.url", "viewport", "[보고 열기]"):
            self.assertIn(s, DEFAULT_RULES, s)
        for m in ("Leader", "AU"):
            with open(os.path.join(Engine.PACKS_DIR, m, "MODULE.md")) as f:
                text = f.read()
            self.assertIn("HTML", text, m)
            self.assertIn("사람(@up)에게 가는 보고 형식", text, m)


if __name__ == "__main__":
    unittest.main()
