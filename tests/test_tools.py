"""매 턴 다시 읽는 기본 컨텍스트 줄이기(issue #196) — 보이는 도구 고르기, 글쓰기 기준 두 번 넣지 않기, tf guide."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

from taskforce.cli import tf_main
from taskforce.sdk.agent_module import TF_GUIDE, TF_GUIDE_MORE, system_prompt
from taskforce.sdk.claude import DEFAULT_TOOLS, _env, run_agent, visible_tools
from taskforce.writing import DEFAULT_RULES

from helpers import script

ARGV_CLAUDE = """
#!{py}
import json, sys
open({out!r}, "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "result": "끝"}}))
"""


class VisibleTools(unittest.TestCase):
    def test_default_from_allowed(self):  # Agent·웹·지연 도구는 빠지고 읽기 도구는 남는다
        self.assertEqual(visible_tools(DEFAULT_TOOLS), "Bash,Read,Write,Edit,Glob,Grep")
        self.assertEqual(visible_tools(["Bash(tf:*)", "Bash(gh issue:*)", "Write"]), "Bash,Write,Read,Glob,Grep")

    def test_explicit(self):
        self.assertEqual(visible_tools(DEFAULT_TOOLS, ["Bash", "Read", "Agent"]), "Bash,Read,Agent")
        self.assertEqual(visible_tools(DEFAULT_TOOLS, ["default"]), "default")

    def test_passed_to_cli(self):
        d = tempfile.mkdtemp(prefix="tf-tools-")
        out = os.path.join(d, "argv.json")
        exe = script(d, "fake-claude", ARGV_CLAUDE.format(py=sys.executable, out=out))
        for tools, want in ((None, "Bash,Write,Read,Glob,Grep"), (["Bash", "Agent"], "Bash,Agent")):
            res = run_agent("x", allowed_tools=["Bash(tf:*)", "Write"], tools=tools, claude=exe)
            self.assertTrue(res.ok)
            with open(out) as f:
                argv = json.load(f)
            self.assertEqual(argv[argv.index("--tools") + 1], want)
            self.assertEqual(argv[argv.index("--allowedTools") + 1:argv.index("--tools")], ["Bash(tf:*)", "Write"])


class AutoMemoryOff(unittest.TestCase):
    def test_env_disables_auto_memory(self):  # CLAUDE*를 지운 뒤에 넣어 남는다(issue #219)
        old = os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY")
        os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "0"
        try:
            env, _ = _env()
        finally:
            if old is None:
                del os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"]
            else:
                os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = old
        self.assertEqual(env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"], "1")


class ShorterPrompt(unittest.TestCase):
    def test_writing_guide_once(self):  # init 틀의 층 규칙에 이미 있으면 두 번 넣지 않는다
        p = system_prompt("너는 DV다.", DEFAULT_RULES)
        self.assertEqual(p.count("## 티켓 글쓰기 기준"), 1)
        self.assertEqual(system_prompt("너는 DV다.", "쉽게 쓴다.").count("## 티켓 글쓰기 기준"), 1)

    def test_details_moved_to_guide(self):
        self.assertNotIn("inner.toml", TF_GUIDE)
        self.assertIn("inner.toml", TF_GUIDE_MORE)
        self.assertIn("tf guide", TF_GUIDE)
        self.assertLess(len(TF_GUIDE), 2600)

    def test_gates_format_in_guide(self):  # 기본 안내가 권하는 [gates]의 형식이 tf guide에 있다(issue #217)
        self.assertIn("[gates]", TF_GUIDE)
        for s in ("[gates]", "TF_TICKET_ID", "300초", '["sh", "-c"', "exit_code"):
            self.assertIn(s, TF_GUIDE_MORE)

    def test_done_checks_purpose(self):  # done 전에 겉 기준이 아니라 요청의 목적을 본다(issue #241)
        self.assertIn("done 전에 요청의 목적까지 이뤘는지 본다", TF_GUIDE)

    def test_tf_guide(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(tf_main(["guide"]), 0)
        self.assertIn("taskforce 중첩", buf.getvalue())
        self.assertIn("update-charter", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
