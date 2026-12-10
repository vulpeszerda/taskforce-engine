"""매 턴 다시 읽는 기본 컨텍스트 줄이기(issue #196) — 보이는 도구 고르기, 글쓰기 기준 두 번 넣지 않기, tf guide."""
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

from taskforce.cli import tf_main
from taskforce.sdk.agent_module import TF_GUIDE, TF_GUIDE_MORE, system_prompt
from taskforce.sdk.claude import DEFAULT_TOOLS, GIT_C_DENY, READ_ONLY_BASH, _env, run_agent, visible_tools, with_read_only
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

    def test_pack_tools(self):  # DV만 Agent를 연다(issue #285). tools를 준 팩이 스킬을 쓰면 Skill도 있어야 스킬이 보인다
        import tomllib
        packs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "taskforce", "packs")
        for name in sorted(os.listdir(packs)):
            p = os.path.join(packs, name, "agent.toml")
            if not os.path.isfile(p):
                continue
            with open(p, "rb") as f:
                tools = tomllib.load(f).get("tools") or []
            self.assertEqual("Agent" in tools, name == "DV", name)
            if tools and os.path.isdir(os.path.join(packs, name, "skills")):
                self.assertIn("Skill", tools, name)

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

    def test_read_only_added(self):  # issue #418 — Read·Bash를 허락한 목록(기본 포함)엔 읽기 전용 명령을 더한다
        d = tempfile.mkdtemp(prefix="tf-tools-")
        out = os.path.join(d, "argv.json")
        exe = script(d, "fake-claude", ARGV_CLAUDE.format(py=sys.executable, out=out))
        for allowed in (None, ["Bash(git:*)", "Read"]):
            self.assertTrue(run_agent("x", allowed_tools=allowed, claude=exe).ok)
            with open(out) as f:
                argv = json.load(f)
            got = argv[argv.index("--allowedTools") + 1:argv.index("--tools")]
            self.assertEqual(got, [*(allowed or DEFAULT_TOOLS), *READ_ONLY_BASH])
            if allowed:  # issue #521 — git을 통째로 허락받은 모듈은 작업본 `git -C W commit`을 쓴다: 거부 목록을 붙이지 않는다
                self.assertNotIn("--disallowedTools", argv)
                continue
            deny = argv[argv.index("--disallowedTools") + 1:]  # issue #518 — git -C 전역 옵션으로 명령 실행 막기
            self.assertIn("Bash(git -C * -c *)", deny)
        self.assertEqual(with_read_only(["Read", "Write"]), ["Read", "Write"])  # Bash가 없으면 Bash를 열지 않는다
        self.assertNotIn("Bash(sort:*)", READ_ONLY_BASH)  # sort -o는 쓴다
        for t in ("Bash(git -C * log *)", "Bash(diff:*)"):  # issue #424·#518
            self.assertIn(t, READ_ONLY_BASH)

    def test_guide_forms_allowed(self):  # issue #446·#518 — 안내가 권하는 꼴은 기본 목록이 실제로 맞혀야 한다
        def match(rule, cmd):  # Claude Code 규칙(실측 #518): 다른 `*`가 없을 때만 끝 `:*`가 "X 뒤에 공백·끝", `*`는 아무 글자
            pat = rule[len("Bash("):-1]
            if pat.endswith(":*") and "*" not in pat[:-2]:
                return re.fullmatch(re.escape(pat[:-2]) + r"( .*)?", cmd) is not None
            return re.fullmatch(re.escape(pat).replace(r"\*", ".*"), cmd) is not None
        rules = [t for t in with_read_only(DEFAULT_TOOLS) if t.startswith("Bash(")]
        for cmd in ("python3 tools/audit-digest.py biz-tf.AU-15 2026-11-18T04:35 biz-tf.LEADER-67",
                    "python3 tools/audit-digest.py", "git -C work/x log --oneline -3",
                    "git -C /Users/u/workspace/biz-tf log --oneline -5", "git -C /a/b log", "git -C /a/b show --stat HEAD",
                    "git -C /a/b status --short", "git -C /a/b diff --stat",
                    "git add agent.toml tools/audit-digest.py skills/periodic-audit/SKILL.md", "git commit -m 'gate 추가'",
                    "tf send /AU improve --title '32%($1.80)' --body-file work/a.md"):
            self.assertTrue(any(match(r, cmd) for r in rules), cmd)
        for cmd in ("git -C /a/b commit -m x", "git -C /a/b push", "git -C /a/b checkout main",  # 쓰기는 열지 않는다
                    'git -C /a commit -m "fix log handling"', "git -C /a push origin log x", "git -C /a checkout -- show",
                    "git -C /a reset --hard HEAD~1 --show-stat-log x"):  # 읽기 단어가 뒤에 든 쓰기(검수 #519)
            self.assertFalse(any(match(r, cmd) for r in rules) and not any(match(r, cmd) for r in GIT_C_DENY), cmd)
        for cmd in ("git -C /a/b -c core.fsmonitor=x status", "git -C /a/b show --output=/tmp/x HEAD"):  # 거부가 앞선다
            self.assertTrue(any(match(r, cmd) for r in GIT_C_DENY), cmd)
        self.assertFalse(match("Bash(python3 tools/:*)", "python3 tools/a.py"))  # #424의 꼴은 못 맞혔다
        self.assertFalse(match("Bash(git -C * log:*)", "git -C /a/b log --oneline -1"))  # #518 전의 꼴도 못 맞혔다

    def test_shell_rule_in_guide(self):  # issue #418·#424·#446 — 한 호출에 한 명령, 여러 줄 글은 파일로, `$`는 작은따옴표
        for s in ("한 호출에 한 명령", "git -C X", "Read·Grep·Glob", "python3 tools/", "--text-file", "작은따옴표", "파일 경로 인자",
                  "`python3 -c`(한 줄도 막힘"):  # issue #458
            self.assertIn(s, TF_GUIDE)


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
        self.assertLess(len(TF_GUIDE), 3215)  # issue #330 tf await 한 줄 · #418 셸 규칙 두 줄 · #424·#446 여러 줄 글·`$`·`<` 두 줄 · #458 `python3 -c` 한 구절 · #470 긴 출력은 파일로 한 줄 · #484 넘길 일은 먼저 보내기 한 구절 · #498 work/ 보존 기한 한 구절 — 기준·형식은 TF_GUIDE_MORE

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
