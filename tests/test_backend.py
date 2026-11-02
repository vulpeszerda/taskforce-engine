"""agent.toml backend로 에이전트 CLI를 고른다(issue #236) — 없으면 claude, grok은 가짜 CLI로 본다(실측 전)."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from taskforce.sdk import agent_module, grok
from taskforce.sdk.claude import AgentResult

from helpers import script

# 가짜 grok: 받은 인자를 args.json에 남기고, 정해 둔 줄을 내고, 정해 둔 코드로 끝난다.
FAKE_GROK = """
#!{py}
import json, os, sys, time
json.dump(sys.argv[1:], open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "args.json"), "w"))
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
                mock.patch.object(grok, "run_agent", agent("grok")), redirect_stdout(out):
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
        self.assert_fails_before_claim('backend = "gpt"\n', "고를 수 있는 값: claude, grok")

    def test_grok_only_default_tools(self):
        self.assert_fails_before_claim('backend = "grok"\nallowed_tools = ["Read"]\n', "기본 도구만")
        self.assert_fails_before_claim('backend = "grok"\ntools = ["Read"]\n', "기본 도구만")
        self.assert_fails_before_claim('backend = "grok"\n', "기본 도구만", skills=True)


if __name__ == "__main__":
    unittest.main()
