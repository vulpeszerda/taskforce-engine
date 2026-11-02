"""agent.toml backend로 에이전트 CLI를 고른다(issue #236·#237) — 없으면 claude, 나머지는 가짜 CLI로 본다(실측 전)."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce.sdk import agent_module, codex, grok, opencode
from taskforce.sdk.claude import AgentResult

from helpers import script

# 가짜 CLI: 받은 인자를 args.json에, 환경 변수를 env.json에 남기고, 정해 둔 줄을 내고, 정해 둔 코드로 끝난다.
FAKE_GROK = """
#!{py}
import json, os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
json.dump(sys.argv[1:], open(os.path.join(here, "args.json"), "w"))
json.dump(dict(os.environ), open(os.path.join(here, "env.json"), "w"))
for line in {lines!r}:
    print(line, flush=True)
sys.stderr.write({err!r})
time.sleep({sleep})
sys.exit({code})
"""


class FakeClient:
    ticket = None
    calls = []

    def call(self, op, **kw):
        FakeClient.calls.append(op)
        return FakeClient.ticket if op == "claim" else {"text": ""}


class Grok(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tf-grok-")
        d = tempfile.mkdtemp(prefix="tf-quota-")
        self.quota = os.path.join(d, "q.json")
        patch = mock.patch.dict(os.environ, {"TASKFORCE_CLAUDE_QUOTA": self.quota,
                                             "TASKFORCE_CLAUDE_USAGE": os.path.join(d, "u.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def run_grok(self, lines=(), err="", code=0, sleep=0, **kw):
        exe = script(self.dir, "fake-grok", FAKE_GROK.format(py=sys.executable, lines=list(lines), err=err,
                                                             code=code, sleep=sleep))
        res = grok.run_agent("일해", cwd=self.dir, grok=exe, **kw)
        with open(os.path.join(self.dir, "args.json")) as f:
            return res, json.load(f)

    def test_args_and_result(self):
        lines = [json.dumps({"role": "user", "content": "일해"}), "로그 줄",
                 json.dumps({"role": "assistant", "content": "끝냈어요"}),
                 json.dumps({"usage": {"prompt_tokens": 10, "completion_tokens": 3}})]
        res, args = self.run_grok(lines, system_prompt="역할", model="grok-4")
        self.assertEqual(args[:2], ["--prompt", "역할\n\n---\n\n일해"])
        self.assertEqual(args[2:4], ["--directory", self.dir])
        self.assertEqual(args[4:], ["--model", "grok-4"])
        self.assertTrue(res.ok)
        self.assertIsNone(res.failure)
        self.assertEqual(res.text, "끝냈어요")
        self.assertEqual(res.usage, {"agent": "grok", "input_tokens": 10, "output_tokens": 3, "cost_usd": None,
                                     "turns": None})

    def test_no_model_no_system_prompt(self):
        res, args = self.run_grok([json.dumps({"role": "assistant", "content": "네"})])
        self.assertEqual(args, ["--prompt", "일해", "--directory", self.dir])
        self.assertEqual(res.usage, {"agent": "grok"})

    def test_missing_cli(self):
        res = grok.run_agent("x", grok=os.path.join(self.dir, "없음"))
        self.assertEqual((res.ok, res.failure), (False, "crash"))
        self.assertIn("grok CLI가 없어요", res.error)

    def test_quota_and_auth_not_shared_with_claude(self):
        res, _ = self.run_grok(err="429 Too Many Requests: retry-after: 120", code=1)
        self.assertEqual((res.failure, res.retry_after), ("quota", 120.0))
        self.assertFalse(os.path.exists(self.quota))  # claude 공용 한도 파일에는 쓰지 않는다
        res, _ = self.run_grok(err="Error: invalid API key", code=1)
        self.assertEqual(res.failure, "auth")

    def test_stall(self):
        res, _ = self.run_grok(sleep=30, stall_timeout=1)
        self.assertTrue(res.stalled)
        self.assertEqual(res.failure, "stall")
        self.assertIn("멈춘 것으로", res.error)


class Cli:
    """codex·opencode 공통 검사(issue #237) — 쓰는 클래스가 mod·name을 정한다."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix=f"tf-{self.name}-")
        d = tempfile.mkdtemp(prefix="tf-quota-")
        self.quota = os.path.join(d, "q.json")
        patch = mock.patch.dict(os.environ, {"TASKFORCE_CLAUDE_QUOTA": self.quota,
                                             "TASKFORCE_CLAUDE_USAGE": os.path.join(d, "u.json")})
        patch.start()
        self.addCleanup(patch.stop)

    def run_cli(self, lines=(), err="", code=0, sleep=0, **kw):
        exe = script(self.dir, f"fake-{self.name}", FAKE_GROK.format(py=sys.executable, lines=list(lines), err=err,
                                                                     code=code, sleep=sleep))
        res = self.mod.run_agent("일해", cwd=self.dir, **{self.name: exe}, **kw)
        with open(os.path.join(self.dir, "args.json")) as f, open(os.path.join(self.dir, "env.json")) as g:
            self.env = json.load(g)
            return res, json.load(f)

    def test_missing_cli(self):
        res = self.mod.run_agent("x", **{self.name: os.path.join(self.dir, "없음")})
        self.assertEqual((res.ok, res.failure), (False, "crash"))
        self.assertIn(f"{self.name} CLI가 없어요", res.error)

    def test_quota_and_auth_not_shared_with_claude(self):
        res, _ = self.run_cli(err="429 Too Many Requests: retry-after: 120", code=1)
        self.assertEqual((res.failure, res.retry_after), ("quota", 120.0))
        self.assertFalse(os.path.exists(self.quota))  # claude 공용 한도 파일에는 쓰지 않는다
        res, _ = self.run_cli(err="Error: invalid API key", code=1)
        self.assertEqual(res.failure, "auth")

    def test_stall(self):
        res, _ = self.run_cli(sleep=30, stall_timeout=1)
        self.assertEqual((res.stalled, res.failure), (True, "stall"))
        self.assertIn("멈춘 것으로", res.error)

    def test_tf_on_path(self):
        self.run_cli()
        shim = self.env["PATH"].split(os.pathsep)[0]  # tf shim(_env) 폴더 — 실행이 끝나면 지운다
        self.assertTrue(os.path.basename(shim).startswith("tf-bin-"))
        self.assertFalse(os.path.exists(shim))


class Codex(Cli, unittest.TestCase):
    mod, name = codex, "codex"

    def test_args_and_result(self):
        lines = [json.dumps({"type": "thread.started"}), "로그 줄",
                 json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "끝냈어요"}}),
                 json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 3}})]
        res, args = self.run_cli(lines, system_prompt="역할", model="gpt-5")
        self.assertEqual(args[:5], ["exec", "--json", "--cd", self.dir, "--skip-git-repo-check"])
        self.assertIn("project_doc_max_bytes=0", args)  # 위 폴더·전역 AGENTS.md를 읽지 않는다
        self.assertIn("sandbox_workspace_write.network_access=true", args)  # tf가 엔진 API에 닿는다
        self.assertEqual(args[-3:], ["--model", "gpt-5", "역할\n\n---\n\n일해"])
        self.assertTrue(res.ok)
        self.assertIsNone(res.failure)
        self.assertEqual(res.text, "끝냈어요")
        self.assertEqual(res.usage, {"agent": "codex", "input_tokens": 10, "output_tokens": 3, "cost_usd": None,
                                     "turns": 1})

    def test_no_model_and_error_event(self):
        res, args = self.run_cli([json.dumps({"type": "turn.failed", "error": {"message": "usage limit reached"}})],
                                 code=1)
        self.assertNotIn("--model", args)
        self.assertEqual(args[-1], "일해")
        self.assertEqual(res.usage, {"agent": "codex"})
        self.assertEqual((res.ok, res.error), (False, "usage limit reached"))


class Opencode(Cli, unittest.TestCase):
    mod, name = opencode, "opencode"

    def test_args_and_result(self):
        lines = [json.dumps({"type": "step_start", "part": {}}), "로그 줄",
                 json.dumps({"type": "text", "part": {"text": "끝냈어요"}}),
                 json.dumps({"type": "step_finish", "part": {"tokens": {"input": 10, "output": 3}, "cost": 0.01}}),
                 json.dumps({"type": "step_finish", "part": {"tokens": {"input": 5, "output": 2}, "cost": 0.02}})]
        res, args = self.run_cli(lines, system_prompt="역할", model="openai/gpt-5")
        self.assertEqual(args, ["run", "--format", "json", "--model", "openai/gpt-5", "역할\n\n---\n\n일해"])
        self.assertTrue(res.ok)
        self.assertEqual(res.text, "끝냈어요")
        self.assertEqual(res.usage["input_tokens"], 15)
        self.assertEqual(res.usage["output_tokens"], 5)
        self.assertAlmostEqual(res.usage["cost_usd"], 0.03)
        self.assertEqual(res.usage["turns"], 2)

    def test_permissions_passed_per_run(self):
        res, args = self.run_cli([json.dumps({"type": "text", "part": {"text": "네"}})])
        self.assertEqual(args, ["run", "--format", "json", "일해"])
        conf = json.loads(self.env["OPENCODE_CONFIG_CONTENT"])  # 셸은 tf만, 홈에 설정 파일을 남기지 않는다
        self.assertEqual(conf["permission"]["bash"], {"*": "deny", "tf *": "allow"})
        self.assertEqual(os.listdir(self.dir).count("opencode.json"), 0)
        self.assertEqual(self.env["OPENCODE_DISABLE_CLAUDE_CODE"], "1")


class Choose(unittest.TestCase):
    def run_main(self, toml, skills=False, env=None):
        root = tempfile.mkdtemp()
        with open(os.path.join(root, "agent.toml"), "w") as f:
            f.write(toml)
        if skills:
            os.makedirs(os.path.join(root, "skills"))
        FakeClient.ticket = {"id": "B-1", "kind": "build", "title": "t", "data": {}}
        FakeClient.calls = []
        seen = []

        def agent(name):
            def run(prompt, **kw):
                seen.append((name, kw["model"]))
                return AgentResult(ok=True, text="끝")
            return run
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"TF_MODULE_ROOT": root, "TF_HOME": root, **(env or {})}), \
                mock.patch.object(agent_module, "Client", FakeClient), \
                mock.patch.object(agent_module, "run_agent", agent("claude")), \
                mock.patch.object(grok, "run_agent", agent("grok")), \
                mock.patch.object(codex, "run_agent", agent("codex")), \
                mock.patch.object(opencode, "run_agent", agent("opencode")), redirect_stdout(out):
            code = agent_module.main()
        return code, seen, json.loads(out.getvalue().splitlines()[-1])

    def test_default_is_claude(self):
        code, seen, _ = self.run_main("", env={"TF_AGENT_MODEL": "sonnet"})
        self.assertEqual((code, seen), (0, [("claude", "sonnet")]))

    def test_grok_skips_instance_claude_model(self):
        code, seen, _ = self.run_main('backend = "grok"\n', env={"TF_AGENT_MODEL": "sonnet"})
        self.assertEqual((code, seen), (0, [("grok", None)]))
        _, seen, _ = self.run_main('backend = "grok"\nmodel = "grok-4"\n')
        self.assertEqual(seen, [("grok", "grok-4")])

    def assert_fails_before_claim(self, toml, words, skills=False):
        code, seen, summary = self.run_main(toml, skills=skills)
        self.assertEqual((code, seen), (1, []))
        self.assertNotIn("claim", FakeClient.calls)  # 티켓을 꺼내지 않는다
        self.assertEqual(summary["failure"], "other")
        self.assertIn(words, summary["error"])

    def test_unknown_backend(self):
        self.assert_fails_before_claim('backend = "gpt"\n', "고를 수 있는 값: claude, grok, codex, opencode")

    def test_grok_only_default_tools(self):
        for b in ("grok", "codex", "opencode"):
            self.assert_fails_before_claim(f'backend = "{b}"\nallowed_tools = ["Read"]\n', "기본 도구만")
            self.assert_fails_before_claim(f'backend = "{b}"\ntools = ["Read"]\n', "기본 도구만")
            self.assert_fails_before_claim(f'backend = "{b}"\n', "기본 도구만", skills=True)

    def test_codex_opencode_chosen(self):
        for b in ("codex", "opencode"):
            code, seen, _ = self.run_main(f'backend = "{b}"\n', env={"TF_AGENT_MODEL": "sonnet"})
            self.assertEqual((code, seen), (0, [(b, None)]))


if __name__ == "__main__":
    unittest.main()
