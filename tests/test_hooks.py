"""티켓 훅(issue #38) — 맞는 사건만 전달, 느린 훅이 엔진을 막지 않음, 실패는 hook.failed로 기록."""
import http.server
import json
import os
import threading
import time
import unittest

from taskforce.core import Engine, TFError

from helpers import module, project, script


def _wait(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _lines(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(x) for x in f if x.strip()]


class Hooks(unittest.TestCase):
    def setUp(self):
        self.dir, _ = project()
        self.cfg = os.path.join(self.dir, ".taskforce", "config.toml")
        self.out = os.path.join(self.dir, "hook.out")

    def _engine(self, hooks_toml):
        with open(self.cfg, "a") as f:
            f.write("\n" + hooks_toml)
        e = Engine(self.dir)
        for mid, acc in (("Leader", ["directive", "decision", "report"]), ("AU", ["audit-request"])):
            e.register(module(self.dir, mid, acc)[1])
        return e

    def _failed(self, e):
        return [ev for ev in e.observe("@outer") if ev["type"] == "hook.failed"]

    def test_command_gets_matching_events_with_ticket_info(self):
        script(self.dir, "notify.sh", f"""
            #!/bin/sh
            cat >> {self.out}
        """)
        e = self._engine('[[hooks]]\non = ["ticket.created", "ticket.progress"]\ncommand = ["./notify.sh"]\n')
        tid = e.send("/Leader", "/AU", "audit-request", {"secret": "본문"})
        e.take("/AU", tid)  # ticket.transition — 이 훅은 받지 않는다
        e.progress("/AU", tid, "40% 진행")
        self.assertTrue(_wait(lambda: len(_lines(self.out)) == 2))
        time.sleep(0.3)
        got = _lines(self.out)
        self.assertEqual([g["type"] for g in got], ["ticket.created", "ticket.progress"])
        info = got[1]["ticket_info"]
        self.assertEqual(info, {"id": tid, "from": "/Leader", "to": "/AU", "kind": "audit-request",
                                "status": "doing", "progress": "40% 진행", "priority": "P2"})
        self.assertNotIn("본문", json.dumps(got, ensure_ascii=False))  # body는 싣지 않는다
        self.assertEqual(got[0]["ticket_info"]["status"], "todo")
        self.assertNotIn("ticket_info", _lines(e.events_path)[-1])  # 관찰 기록 파일에는 요약을 쓰지 않는다
        self.assertEqual(self._failed(e), [])

    def test_slow_hook_does_not_block_and_times_out(self):
        script(self.dir, "slow.sh", """
            #!/bin/sh
            sleep 5
        """)
        e = self._engine('[[hooks]]\non = ["ticket"]\ncommand = ["./slow.sh"]\ntimeout = "0.5s"\n')
        t0 = time.time()
        for _ in range(3):
            e.send("/Leader", "/AU", "audit-request", {})
        self.assertLess(time.time() - t0, 1.0)  # 엔진은 훅을 기다리지 않는다
        self.assertTrue(_wait(lambda: len(self._failed(e)) >= 1))
        f = self._failed(e)[0]
        self.assertEqual(f["event_type"], "ticket.created")
        self.assertEqual(f["hook"], 0)
        self.assertIn("시간 제한", f["reason"])

    def test_failing_command_recorded(self):
        script(self.dir, "fail.sh", """
            #!/bin/sh
            echo boom >&2
            exit 3
        """)
        e = self._engine('[[hooks]]\non = ["ticket.created"]\ncommand = ["./fail.sh"]\n')
        tid = e.send("/Leader", "/AU", "audit-request", {})
        self.assertTrue(_wait(lambda: len(self._failed(e)) == 1))
        time.sleep(0.3)
        f = self._failed(e)
        self.assertEqual(len(f), 1)  # hook.failed는 훅으로 다시 보내지 않는다(끝없는 반복 없음)
        self.assertEqual(f[0]["ticket"], tid)
        self.assertIn("종료 코드 3", f[0]["reason"])
        self.assertIn("boom", f[0]["reason"])

    def test_url_hook_posts_json(self):
        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers["Content-Length"])
                got.append((self.headers["Content-Type"], json.loads(self.rfile.read(n))))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        e = self._engine(f'[[hooks]]\non = ["ticket.transition"]\nurl = "http://127.0.0.1:{srv.server_port}/hook"\n')
        tid = e.send("/Leader", "/AU", "audit-request", {})
        e.take("/AU", tid)
        e.done("/AU", tid, "결과 내용")
        self.assertTrue(_wait(lambda: len(got) == 2))
        self.assertEqual(got[0][0], "application/json")
        self.assertEqual([(g["from"], g["to"]) for _, g in got], [("todo", "doing"), ("doing", "done")])
        self.assertEqual(got[1][1]["ticket_info"]["status"], "done")
        self.assertNotIn("결과 내용", json.dumps(got, ensure_ascii=False))

    def test_unreachable_url_recorded(self):
        e = self._engine('[[hooks]]\non = ["ticket.created"]\nurl = "http://127.0.0.1:9/hook"\ntimeout = 1\n')
        e.send("/Leader", "/AU", "audit-request", {})
        self.assertTrue(_wait(lambda: len(self._failed(e)) == 1))

    def test_bad_config_rejected(self):
        for bad in ('[[hooks]]\non = ["ticket"]\n',  # command·url 둘 다 없음
                    '[[hooks]]\non = ["ticket"]\ncommand = ["x"]\nurl = "http://a"\n',
                    '[[hooks]]\non = []\ncommand = ["x"]\n',
                    '[[hooks]]\non = ["ticket"]\nurl = "ftp://a"\n'):
            d, _ = project()
            with open(os.path.join(d, ".taskforce", "config.toml"), "a") as f:
                f.write("\n" + bad)
            with self.assertRaisesRegex(TFError, "훅 설정"):
                Engine(d)

    def test_no_hooks_by_default(self):
        self.assertIsNone(Engine(self.dir).hooks)


if __name__ == "__main__":
    unittest.main()
