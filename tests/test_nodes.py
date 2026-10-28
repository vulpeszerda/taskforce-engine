"""노드 트리(issue #78) — 엔진이 스스로 노드 목록에 오르고, TF_NODE로 부모를 알고, 대시보드·허브가 트리로 본다."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from taskforce import dashboard, hub, nodes
from taskforce.core import Engine
from taskforce.dashboard import Dashboard
from taskforce.server import Service

from helpers import module, script


def layer(parent_dir, name, layer="/", tf_node=None):
    """층 하나를 만든다 — tf_node가 있으면 그 환경에서(모듈 안에서 뜬 것처럼) init·등록."""
    d = os.path.join(parent_dir, name)
    os.makedirs(d)
    env = {"TF_NODE": tf_node} if tf_node else {}
    with mock.patch.dict(os.environ, env):
        e = Engine.init(d, layer=layer)
        nodes.register(e, 30)
    return e


class NodeList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tf-tree-")
        os.environ["TASKFORCE_NODES"] = os.path.join(self.tmp, "nodes.toml")

    def test_init_records_parent_and_inherits_instance(self):
        root = layer(self.tmp, "tftf")
        self.assertEqual(nodes.node_id(root), "tftf:/")
        child = layer(self.tmp, "dvinner", "/DV", tf_node="tftf:/")
        self.assertEqual(child.cfg["parent"], "tftf:/")
        self.assertEqual(child.cfg["instance"], "tftf")  # 폴더 이름이 아니라 부모의 인스턴스 이름
        self.assertEqual(nodes.node_id(child), "tftf:/DV")
        self.assertEqual(Engine(root.project).cfg["parent"], "")  # 루트는 부모를 적지 않는다

    def test_two_level_tree(self):
        root = layer(self.tmp, "tftf")
        layer(self.tmp, "dv", "/DV", tf_node="tftf:/")
        layer(self.tmp, "dvl", "/DV/Leader", tf_node="tftf:/DV")
        rows = nodes.listing()
        self.assertEqual([n["id"] for n in rows], ["tftf:/", "tftf:/DV", "tftf:/DV/Leader"])
        self.assertTrue(all(n["alive"] for n in rows))
        lines = nodes.tree_lines(rows)
        self.assertTrue(lines[0].startswith("tftf:/ ") and lines[1].startswith("  tftf:/DV ")
                        and lines[2].startswith("    tftf:/DV/Leader "), lines)
        self.assertTrue(nodes.is_below(rows, "tftf:/DV/Leader", "tftf:/"))
        self.assertFalse(nodes.is_below(rows, "tftf:/", "tftf:/DV"))
        nodes.stopped(root)
        self.assertEqual([n["id"] for n in nodes.listing()], ["tftf:/DV", "tftf:/DV/Leader"])
        self.assertFalse(next(n for n in nodes.listing(True) if n["id"] == "tftf:/")["alive"])

    def test_dead_pid_or_stale_is_not_alive(self):
        e = layer(self.tmp, "a")
        n = nodes.load()[0]
        self.assertTrue(nodes.alive(n))
        self.assertFalse(nodes.alive(dict(n, alive_at=time.time() - 91)))  # 하트비트 30초 × 3번 넘음
        self.assertFalse(nodes.alive(dict(n, pid=2 ** 22 + 12345)))
        nodes.touch(e)
        self.assertEqual(len(nodes.load()), 1)  # 같은 경로는 한 항목

    def test_cli_path(self):
        """항목의 cli = 엔진을 띄운 taskforce 실행 파일(issue #79) — 그 파일로 떴으면 그것, 아니면 파이썬 옆의 것."""
        exe = os.path.join(self.tmp, "venv", "bin", "taskforce")
        os.makedirs(os.path.dirname(exe))
        open(exe, "w").close()
        with mock.patch("sys.argv", [exe, "run", "x"]):
            layer(self.tmp, "a")
        self.assertEqual(nodes.load()[0]["cli"], exe)
        with mock.patch("sys.argv", ["-c"]), mock.patch("sys.executable", os.path.join(self.tmp, "venv", "bin", "python3")):
            self.assertEqual(nodes.cli_path(), exe)
        with mock.patch("sys.argv", ["-c"]), mock.patch("sys.executable", os.path.join(self.tmp, "python3")):
            self.assertEqual(nodes.cli_path(), "")

    def test_service_registers_and_runner_passes_tf_node(self):
        e = layer(self.tmp, "svc")
        md, mp = module(e.project, "M", ["ops"], command=["./run"])
        script(md, "run", '#!/bin/bash\necho -n "$TF_NODE" > "$TF_HOME/node.txt"\n')
        e.register(mp)
        e.send("@outer", "/M", "ops", {"action": "x"}, _trusted=True)
        svc, stop = Service(e), []
        th = threading.Thread(target=svc.serve, kwargs={"beat": 0.05, "until": lambda: stop}, daemon=True)
        th.start()
        try:
            out = os.path.join(md, "node.txt")
            end = time.time() + 10
            while time.time() < end and not os.path.exists(out):
                time.sleep(0.05)
            with open(out) as f:
                self.assertEqual(f.read(), "svc:/")
            self.assertEqual(nodes.load()[0]["state"], "running")
            self.assertEqual(nodes.load()[0]["pid"], os.getpid())
        finally:
            stop.append(1)
            svc._wake.set()
            th.join(5)
        self.assertEqual(nodes.load()[0]["state"], "stopped")
        # 부모 엔진은 자식 정보를 저장하지 않는다 — 노드 목록은 자기 항목뿐, 층 DB에도 없다
        self.assertEqual([n["id"] for n in nodes.load()], ["svc:/"])


class InnerView(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tf-tree-")
        os.environ["TASKFORCE_NODES"] = os.path.join(self.tmp, "nodes.toml")
        self.root = layer(self.tmp, "tftf")
        self.inner = layer(self.tmp, "dv", "/DV", tf_node="tftf:/")
        layer(self.tmp, "dvl", "/DV/Leader", tf_node="tftf:/DV")
        layer(self.tmp, "other", "/")  # 다른 루트 — 이 층 아래가 아니다
        _, mp = module(self.inner.project, "Leader", ["directive"])
        self.inner.register(mp)
        self.tid = self.inner.send("@outer", "/Leader", "directive", {"text": "안쪽 일"})
        self.d = Dashboard(self.root, port=0, events_wait=0.2)
        threading.Thread(target=self.d.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.d.server_address[1]}"

    def tearDown(self):
        self.d.shutdown()
        self.d.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as ex:
            return ex.code, json.loads(ex.read())

    def test_tree_and_readonly_inner_board(self):
        st, t = self.get("/api/nodes")
        self.assertEqual((st, t["self"], [c["id"] for c in t["children"]]), (200, "tftf:/", ["tftf:/DV"]))
        st, b = self.get("/api/inner/board?node=tftf:/DV")
        self.assertEqual(st, 200)
        self.assertTrue(b["readonly"])
        self.assertEqual((b["layer"], b["crumbs"]), ("/DV", ["tftf:/", "tftf:/DV"]))
        self.assertEqual([c["id"] for c in b["children"]], ["tftf:/DV/Leader"])
        todo = next(m for m in b["modules"] if m["address"] == "/Leader")["todo"]
        self.assertEqual([x["id"] for x in todo], [self.tid])
        st, full = self.get(f"/api/inner/ticket/{self.tid}?node=tftf:/DV")
        self.assertEqual((st, full["body"]["text"]), (200, "안쪽 일"))
        self.assertEqual(self.get("/api/inner/board?node=tftf:/DV/Leader")[0], 200)  # 여러 겹도

    def test_inner_only_for_descendants_and_no_writes(self):
        self.assertEqual(self.get("/api/inner/board?node=other:/")[0], 400)
        self.assertEqual(self.get("/api/inner/board?node=tftf:/")[0], 400)  # 자기 자신은 안쪽이 아니다
        with self.assertRaises(dashboard.TFError):
            dashboard.inner(self.root, "nope:/")
        # 처리(POST)는 이 층에만 — 안쪽 노드를 줘도 안쪽 티켓은 그대로
        req = urllib.request.Request(self.base + "/api/note?node=tftf:/DV", method="POST",
                                     data=json.dumps({"id": self.tid, "text": "x"}).encode(),
                                     headers={"Content-Type": "application/json", "X-Taskforce": "dashboard"})
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(req)
        self.assertFalse([x for x in self.inner.get("@outer", self.tid)["thread"] if x["text"] == "x"])

    def test_hub_cards_are_root_nodes(self):
        cfg = {"auth": {}, "instances": {"tftf": {"url": "http://127.0.0.1:1"}, "gone": {"url": "http://127.0.0.1:2"}}}
        rows = nodes.listing()
        got = [(n and n["id"], name) for n, name in hub.roots(cfg, rows)]
        self.assertEqual(got, [("other:/", None), ("tftf:/", "tftf"), (None, "gone")])
        page = hub._index(cfg, {}, {"csrf": "c"}, rows)
        self.assertIn("└ DV", page)
        self.assertIn("└ Leader", page)
        self.assertIn("taskforce hub add other", page)


if __name__ == "__main__":
    unittest.main()
