"""받는 종류별 모델(issue #194) — agent.toml [models]가 그 종류의 model을 덮어쓰고, 쓴 모델을 실행 요약에 남긴다."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce.sdk import agent_module
from taskforce.sdk.claude import AgentResult


class FakeClient:
    ticket = None

    def call(self, op, **kw):
        return FakeClient.ticket if op == "claim" else {"text": ""}


class Models(unittest.TestCase):
    def run_main(self, kind, toml, env=None):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write(toml)
        FakeClient.ticket = {"id": "M-1", "kind": kind, "title": "t", "data": {}}
        seen = []

        def agent(prompt, **kw):
            seen.append(kw["model"])
            self.effort = kw.get("effort")
            return AgentResult(ok=True, text="끝")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root, **(env or {})}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent), redirect_stdout(out):
            agent_module.main()
        return seen[0], json.loads(out.getvalue().splitlines()[-1])["model"]

    def test_effort_passed(self):  # issue #432 — agent.toml 맨 위 effort를 러너에 넘긴다
        self.run_main("build", 'effort = "high"\n')
        self.assertEqual(self.effort, "high")
        self.run_main("build", "")
        self.assertIsNone(self.effort)

    def test_kind_override(self):
        self.assertEqual(self.run_main("report", 'model = "opus"\n[models]\nreport = "haiku"\n'), ("haiku", "haiku"))

    def test_other_kind_uses_module_model(self):
        self.assertEqual(self.run_main("build", 'model = "opus"\n[models]\nreport = "haiku"\n'), ("opus", "opus"))

    def test_no_model_falls_back_to_env_then_cli_default(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("TF_AGENT_MODEL", None)
            self.assertEqual(self.run_main("build", '[models]\nreport = "haiku"\n'), (None, None))
        self.assertEqual(self.run_main("build", "", {"TF_AGENT_MODEL": "sonnet"}), ("sonnet", "sonnet"))

    def test_summary_prompt_chars(self):
        """실행 요약에 그 실행의 시스템 프롬프트 글자 수를 남긴다(issue #205)."""
        root = tempfile.mkdtemp()
        FakeClient.ticket = {"id": "M-1", "kind": "build", "title": "t", "data": {}}
        seen = []

        def agent(prompt, **kw):
            seen.append(kw["system_prompt"])
            return AgentResult(ok=True, text="끝")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent), redirect_stdout(out):
            agent_module.main()
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["prompt_chars"], len(seen[0]))

    def test_core_pack_defaults(self):
        """코어 팩은 받는 종류별 기본 모델을 두지 않는다(issue #392 — #257의 sonnet 기본값이 실측에서 더 비쌌다)."""
        import tomllib
        from taskforce.core import Engine
        for pack in os.listdir(Engine.PACKS_DIR):
            p = os.path.join(Engine.PACKS_DIR, pack, "agent.toml")
            if os.path.exists(p):
                with open(p, "rb") as f:
                    self.assertNotIn("models", tomllib.load(f), pack)


if __name__ == "__main__":
    unittest.main()
