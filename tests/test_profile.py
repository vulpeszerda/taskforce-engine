"""init 프로필(issue #331) — full은 역할 셋을 두고, worker는 역할을 비운다. 빈 역할의 권한은 @outer만, 엔진 알림은 없다."""
import os
import tempfile
import tomllib
import unittest
from unittest import mock

from taskforce.core import Engine, TFError

from helpers import module


def roles(e):
    return e.cfg["leader"], e.cfg["auditor"], e.cfg["registrar"]


class ProfileTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def test_default_top_is_full(self):
        e = Engine.init(self.d)
        self.assertEqual(roles(e), ("/Leader", "/AU", "/DV"))
        self.assertEqual(e.cfg["architect"], "/AR")  # issue #396

    def test_default_nested_is_worker(self):
        with mock.patch.dict(os.environ, {"TF_NODE": "x:/M"}):
            e = Engine.init(self.d)
        self.assertEqual(roles(e), (None, None, None))
        self.assertIsNone(e.cfg["architect"])
        with open(os.path.join(self.d, ".taskforce", "config.toml"), "rb") as f:
            c = tomllib.load(f)
        self.assertEqual((c["leader"], c["parent"]), ("", "x:/M"))

    def test_explicit_profile_wins(self):
        with mock.patch.dict(os.environ, {"TF_NODE": "x:/M"}):
            e = Engine.init(self.d, profile="full")
        self.assertEqual(roles(e), ("/Leader", "/AU", "/DV"))
        e = Engine.init(tempfile.mkdtemp(), profile="worker")
        self.assertEqual(roles(e), (None, None, None))
        with self.assertRaises(TFError):
            Engine.init(tempfile.mkdtemp(), profile="front")

    def test_existing_config_untouched(self):
        Engine.init(self.d)
        e = Engine.init(self.d, profile="worker")
        self.assertEqual(roles(e), ("/Leader", "/AU", "/DV"))

    def test_worker_layer_runs_without_roles(self):
        e = Engine.init(self.d, profile="worker")
        e.register(module(self.d, "Builder", accepts=["build"])[1])
        e.incident("Builder", "테스트 실패")  # Leader가 없으면 티켓 없이 기록만
        self.assertEqual(e.store.db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 0)
        tid = e.send("@outer", "/Builder", "build", "빌드", title="빌드")
        self.assertEqual(e.get("@outer", tid)["to_addr"], "/Builder")
        with self.assertRaisesRegex(TFError, "등록 담당\\(없음\\)"):
            e.uninstall("/Builder", "Builder", "T-1")


if __name__ == "__main__":
    unittest.main()
