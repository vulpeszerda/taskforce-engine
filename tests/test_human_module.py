"""사람 창구의 모듈 보기·모델 바꾸기(issue #382) — 실행 때와 같은 시스템 프롬프트, agent.toml 맨 위 model만 고침."""
import contextlib
import io
import json
import os
import tomllib
import unittest
from unittest import mock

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
        mc = r["model_choices"]
        self.assertEqual((mc["backend"], mc["choices"]), ("claude", ["", "opus", "sonnet", "haiku"]))
        efforts = list(am.CLAUDE_EFFORTS)
        self.assertEqual(mc["backends"]["claude"]["models"],
                         [{"model": "", "efforts": efforts}, {"model": "opus", "efforts": efforts},
                          {"model": "sonnet", "efforts": efforts}, {"model": "haiku", "efforts": None}])
        self.assertEqual(set(mc["backends"]), set(am.BACKENDS))
        code, r, _ = self.run_cli("show", "Leader")  # SDK 에이전트 모듈이 아니면 설정만
        self.assertEqual((code, r["system_prompt"], r["models"], r["model_choices"]), (0, None, None, None))

    def test_model_choices_unknown_for_other_backend(self):  # issue #391 — 엔진이 목록을 모르면 None(아무 이름)
        with open(self.toml, "w") as f:
            f.write('backend = "grok"\nmodel = "grok-4"\n')
        with mock.patch("shutil.which", lambda x: None if x == "kimi" else "/bin/" + x):
            code, r, _ = self.run_cli("show", "DV")
        mc = r["model_choices"]
        self.assertEqual((code, mc["backend"], mc["choices"]), (0, "grok", None))
        self.assertEqual(mc["backends"]["grok"], {"models": None, "efforts": None, "error": None})  # effort 없음
        self.assertEqual(mc["backends"]["codex"], {"models": None, "efforts": ["low", "medium", "high"], "error": None})
        self.assertIn("kimi CLI가 이 기기에 없어요", mc["backends"]["kimi"]["error"])  # issue #432 — 못 쓰는 CLI

    def test_set_model_rewrites_top_level_only(self):
        seq = self.e.last_seq()
        code, r, _ = self.run_cli("set-model", "DV", "opus", "--via", "moonlet", "--user", "roy")
        self.assertEqual(code, 0)
        self.assertEqual((r["before"]["model"], r["model"], r["applies"], r["kept_by_kind"]),
                         ("sonnet", "opus", "다음 실행부터", [{"module": "DV", "kind": "report", "backend": None, "model": "haiku"}]))
        with open(self.toml, "rb") as f:
            conf = tomllib.load(f)
        self.assertEqual((conf["model"], conf["models"], conf["stall"]), ("opus", {"report": "haiku"}, "10m"))
        ev = [x for x in self.e.events_after(seq) if x["type"] == "module.model_set"]
        self.assertEqual([(x["before"]["model"], x["after"]["model"], x["user"], x["via"]) for x in ev],
                         [("sonnet", "opus", "roy", "moonlet")])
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

    def read(self):
        with open(self.toml, "rb") as f:
            return tomllib.load(f)

    def test_set_effort_and_backend(self):  # issue #432
        code, r, _ = self.run_cli("set-model", "DV", "--effort", "high")
        self.assertEqual((code, r["after"]), (0, {"backend": None, "model": "sonnet", "effort": "high"}))
        self.assertEqual(self.read()["effort"], "high")
        code, _, _ = self.run_cli("set-model", "DV", "haiku")  # haiku는 effort 없음 — 고른 effort를 기본으로
        self.assertEqual((code, self.read().get("effort")), (0, None))
        code, _, err = self.run_cli("set-model", "DV", "--effort", "high")  # haiku에 effort를 직접 주면 거절
        self.assertEqual(code, 1)
        self.assertIn("effort 없음", err)
        self.run_cli("set-model", "DV", "opus", "--effort", "max")
        code, r, _ = self.run_cli("set-model", "DV", "--backend", "codex")  # backend가 바뀌면 model·effort는 기본으로
        self.assertEqual(r["after"], {"backend": "codex", "model": None, "effort": None})
        conf = self.read()
        self.assertEqual((conf["backend"], "model" in conf, "effort" in conf, conf["stall"]), ("codex", False, False, "10m"))
        code, r, _ = self.run_cli("set-model", "DV", "gpt-5", "--backend", "codex", "--effort", "low")  # 같은 backend는 그대로
        self.assertEqual(r["after"], {"backend": "codex", "model": "gpt-5", "effort": "low"})
        for args in (("--backend", "nope"), ("--effort", "max")):  # 모르는 backend · codex에 없는 단계
            code, _, err = self.run_cli("set-model", "DV", *args)
            self.assertEqual(code, 1, args)

    def test_set_all(self):  # issue #432 — 층의 SDK 에이전트 모듈 전부, 미리보기
        home, p = module(self.dir, "AU", ["audit"], command=AGENT)
        self.e.register(p)
        with open(os.path.join(home, "agent.toml"), "w") as f:
            f.write('model = "opus"\n')
        code, r, _ = self.run_cli("set-all", "--model", "opus", "--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual((r["dry_run"], [x["module"] for x in r["changed"]], r["unchanged"], r["skipped"]),
                         (True, ["DV"], ["AU"], ["Leader"]))
        self.assertEqual(r["changed"][0]["before"]["model"], "sonnet")
        self.assertEqual(r["kept_by_kind"], [{"module": "DV", "kind": "report", "backend": None, "model": "haiku"}])
        self.assertEqual(self.read()["model"], "sonnet")  # 미리보기는 바꾸지 않는다
        seq = self.e.last_seq()
        code, r, _ = self.run_cli("set-all", "--backend", "codex")
        self.assertEqual((code, sorted(x["module"] for x in r["changed"])), (0, ["AU", "DV"]))
        self.assertEqual((self.read()["backend"], "model" in self.read()), ("codex", False))
        self.assertEqual(len([x for x in self.e.events_after(seq) if x["type"] == "module.model_set"]), 2)
        code, _, _ = self.run_cli("set-all", "--effort", "xhigh")  # codex에 없는 단계 — 하나라도 거절이면 아무것도 안 바꿈
        self.assertEqual((code, "effort" in self.read()), (1, False))


if __name__ == "__main__":
    unittest.main()
