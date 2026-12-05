"""같은 기계의 다른 인스턴스 Leader에 지시를 바로 넘기는 주소 @peer:<인스턴스>(issue #505)."""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

import helpers  # noqa: F401 — 노드 목록을 임시 파일로
from helpers import module
from taskforce import dashboard, nodes
from taskforce.core import Engine, TFError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cli(d, body=None):
    """그 인스턴스의 `taskforce` 실행 파일 대신 — 이 작업본의 taskforce를 부른다."""
    p = os.path.join(d, "taskforce")
    with open(p, "w") as f:
        f.write(body or f"#!/bin/sh\nPYTHONPATH={ROOT} exec {sys.executable} -c "
                        "'import sys; from taskforce.cli import engine_main; sys.exit(engine_main())' \"$@\"\n")
    os.chmod(p, 0o755)
    return p


class Peer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tf-peer-")
        self._env = mock.patch.dict(os.environ, {"TASKFORCE_NODES": os.path.join(self.tmp, "nodes.toml")})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.a = self._layer("tftf")
        self.b = self._layer("moon")
        self.a.cfg["peers"] = ["moon"]
        for e in (self.a, self.b):
            _, mp = module(e.project, "Leader", ["directive", "report"])
            e.register(mp)
            _, mp = module(e.project, "W", ["task"])
            e.register(mp)
        self.cli = _cli(self.tmp)
        self._node("moon", cli=self.cli)
        # 보내는 Leader가 지금 하고 있는 티켓
        self.cur = self.a.send("@outer", "/Leader", "directive", "할 일", title="지금 일")
        with self.a.store.tx() as db:
            db.execute("UPDATE tickets SET status='doing', run_id='R1' WHERE id=?", (self.cur,))

    def _layer(self, name, layer="/"):
        d = os.path.join(self.tmp, name)
        os.makedirs(d)
        e = Engine.init(d, instance=name, layer=layer)
        nodes.register(e, 30)
        return e

    def _node(self, name, **kw):
        e = self.a if name == "tftf" else self.b
        nodes._update(e.project, lambda n: dict(n, **kw))

    def send(self, actor="/Leader", to="@peer:moon", kind="directive", **kw):
        return self.a.send(actor, to, kind, kw.pop("body", "moonlet에서 이걸 해 줘"), title="넘길 지시", run="R1", **kw)

    def test_sends_directive_to_peer_leader(self):
        r = self.send(priority="P1")
        self.assertEqual((r["peer"], r["alive"]), ("moon", True))
        self.assertNotIn("notice", r)
        t = self.b.store.ticket(r["id"])
        self.assertEqual((t["from_addr"], t["to_addr"], t["kind"], t["title"], t["priority"]),
                         ("@outer", "/Leader", "directive", "넘길 지시", "P1"))
        self.assertTrue(t["body"].startswith(f"> 보낸 곳: tftf /Leader ({self.cur})"))
        self.assertIn("moonlet에서 이걸 해 줘", t["body"])
        thread = [x["text"] for x in self.b.store.db.execute("SELECT text FROM thread WHERE ticket_id=?", (r["id"],))]
        self.assertIn(f"다른 인스턴스 tftf(/Leader {self.cur})가 보냄(@peer)", thread)
        mine = [x["text"] for x in self.a.store.db.execute("SELECT text FROM thread WHERE ticket_id=?", (self.cur,))]
        self.assertTrue(any(r["id"] in x for x in mine))
        self.assertTrue(any(x["type"] == "peer.sent" and x["id"] == r["id"] for x in self._events()))

    def test_attachment_passes_with_name(self):
        h = self.a.attach_put("/Leader", b"hello", "note.txt")
        r = self.send(attachments=[h])
        got = [x["hash"] for x in self.b.store.db.execute("SELECT hash FROM ticket_attachments WHERE ticket_id=?",
                                                          (r["id"],))]
        self.assertEqual(got, [h])
        name = self.b.store.db.execute("SELECT name FROM attachments").fetchone()["name"]
        self.assertEqual(name, "note.txt")

    def _events(self):
        with open(self.a.events_path) as f:
            return [json.loads(x) for x in f if x.strip()]

    def test_rejections(self):
        cases = [dict(actor="/W"), dict(to="@peer:other"), dict(kind="report"),
                 dict(blocks=self.cur), dict(fyi=True), dict(after=[self.cur])]
        for kw in cases:
            with self.subTest(kw=kw), self.assertRaises(TFError):
                self.send(**kw)
        self.assertEqual(self.b.store.db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 0)
        self.assertTrue(any(x["type"] == "peer.rejected" for x in self._events()))

    def test_inner_layer_rejected(self):
        self.a.cfg["layer"] = "/DV"
        with self.assertRaises(TFError):
            self.send()

    def test_stopped_peer_still_gets_ticket(self):
        self._node("moon", state="stopped")
        r = self.send()
        self.assertFalse(r["alive"])
        self.assertIn("켜지면", r["notice"])
        self.assertTrue(self.b.store.ticket(r["id"]))

    def test_paused_peer_returns_notice(self):
        with self.b.store.tx():
            self.b.store.meta_set("instance:paused", {"by": "@outer", "reason": "x", "at": 0})
        r = self.send()
        self.assertEqual(r["notice"], Engine.INSTANCE_PAUSED_NOTICE)

    def test_missing_node_cli_or_timeout_rejected_without_lock(self):
        self._node("moon", cli=os.path.join(self.tmp, "none"))
        with self.assertRaises(TFError):
            self.send()
        slow = _cli(os.path.join(self.tmp), "#!/bin/sh\nsleep 5\n")
        self._node("moon", cli=slow)
        held = []
        with mock.patch.object(Engine, "PEER_TIMEOUT", 1):
            def probe():  # 기다리는 동안 다른 쪽이 잠금을 잡을 수 있어야 한다
                held.append(self.a.lock.acquire(timeout=0.5))
                if held[-1]:
                    self.a.lock.release()
            th = threading.Timer(0.3, probe)
            th.start()
            with self.assertRaises(TFError) as cm:
                self.send()
            th.join()
        self.assertIn("초 안에", str(cm.exception))
        self.assertEqual(held, [True])
        nodes._update(self.b.project, lambda n: None)
        with self.assertRaises(TFError):
            self.send()

    def test_directory_lists_peers(self):
        d = {x["address"]: x for x in self.a.directory()}
        self.assertTrue(d["@peer:moon"]["alive"])
        self.assertNotIn("@peer:moon", {x["address"] for x in self.b.directory()})

    def test_record_via_hub_text_unchanged(self):
        tid = self.b.send("@outer", "/Leader", "directive", "x", title="y")
        dashboard.record_via(self.b, "hub", "me", "send", {"id": tid})
        thread = [x["text"] for x in self.b.store.db.execute("SELECT text FROM thread WHERE ticket_id=?", (tid,))]
        self.assertIn("사람(@outer)이 허브 경유로 처리: send — me", thread)


if __name__ == "__main__":
    unittest.main()
