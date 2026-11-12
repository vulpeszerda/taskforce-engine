"""사람 창구의 모듈 보기·모델 바꾸기(issue #382) — 실행 때와 같은 시스템 프롬프트, agent.toml 맨 위 model만 고침."""
import contextlib
import io
import json
import os
import tomllib
import unittest

from taskforce import cli
from taskforce.sdk import agent_module as am

from helpers import module, project

AGENT = ["python3", "-m", "taskforce.sdk.agent_module"]


class HumanModule(unittest.TestCase):
    def setUp(self):
        self.dir, self.e = project()
        self.e.register(module(self.dir, "Leader", ["directive", "decision", "report"])[1])
        self.home, p = module(self.dir, "DV", ["ops", "report"], command=AGENT)
        self.e.register(p)
        with open(os.path.join(self.home, "MODULE.md"), "w") as f:
            f.write("# DV 플레이북\n")
        self.toml = os.path.join(self.home, "agent.toml")
        with open(self.toml, "w") as f:
            f.write('# 설정\nmodel = "sonnet"\nstall = "10m"\n\n[models]\nreport = "haiku"\n')

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.engine_main(["module", args[0], self.dir, *args[1:]])
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def test_module_shows_config_and_prompt(self):
        code, r, _ = self.run_cli("show", "/DV")
        self.assertEqual(code, 0)
        self.assertEqual(r["home"], self.home)
        self.assertEqual(r["models"]["ops"], {"backend": "claude", "model": "sonnet"})
        self.assertEqual(r["models"]["report"], {"backend": "claude", "model": "haiku"})
        self.assertEqual(r["system_prompt"], am.system_prompt("# DV 플레이북\n", self.e.rules("/DV")["text"]))
        self.assertIn("일하는 법 (taskforce 모듈)", r["system_prompt"])
        self.assertEqual(r["model_choices"], {"backend": "claude", "choices": ["", "opus", "sonnet", "haiku"]})
        code, r, _ = self.run_cli("show", "Leader")  # SDK 에이전트 모듈이 아니면 설정만
        self.assertEqual((code, r["system_prompt"], r["models"], r["model_choices"]), (0, None, None, None))

    def test_model_choices_unknown_for_other_backend(self):  # issue #391 — 엔진이 목록을 모르면 None(아무 이름)
        with open(self.toml, "w") as f:
            f.write('backend = "grok"\nmodel = "grok-4"\n')
        code, r, _ = self.run_cli("show", "DV")
        self.assertEqual((code, r["model_choices"]), (0, {"backend": "grok", "choices": None}))

    def test_set_model_rewrites_top_level_only(self):
        seq = self.e.last_seq()
        code, r, _ = self.run_cli("set-model", "DV", "opus", "--via", "moonlet", "--user", "roy")
        self.assertEqual(code, 0)
        self.assertEqual((r["before"], r["model"], r["applies"], r["kept_by_kind"]),
                         ("sonnet", "opus", "다음 실행부터", ["report"]))
        with open(self.toml, "rb") as f:
            conf = tomllib.load(f)
        self.assertEqual((conf["model"], conf["models"], conf["stall"]), ("opus", {"report": "haiku"}, "10m"))
        ev = [x for x in self.e.events_after(seq) if x["type"] == "module.model_set"]
        self.assertEqual([(x["before"], x["model"], x["user"], x["via"]) for x in ev], [("sonnet", "opus", "roy", "moonlet")])
        code, r, _ = self.run_cli("set-model", "DV", "")  # 빈 값 = 기본(줄을 지움)
        with open(self.toml, "rb") as f:
            self.assertNotIn("model", tomllib.load(f))
        self.assertEqual((code, r["model"]), (0, None))

    def test_set_model_creates_file_and_rejects(self):
        os.remove(self.toml)
        code, _, _ = self.run_cli("set-model", "DV", "claude-opus-5-5[1m]")
        self.assertEqual(code, 0)
        with open(self.toml, "rb") as f:
            self.assertEqual(tomllib.load(f), {"model": "claude-opus-5-5[1m]"})
        for args in (("DV", 'x"\ny'), ("Leader", "opus"), ("NOPE", "opus")):
            code, _, err = self.run_cli("set-model", *args)
            self.assertEqual(code, 1)
            self.assertIn("error", err)


if __name__ == "__main__":
    unittest.main()
