"""모듈 홈의 스킬(skills/) 켜기 — 격리는 유지(issue #210·#229)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

from taskforce.sdk.claude import run_agent, skill_args

from helpers import script

ARGV_CLAUDE = """
#!{py}
import json, sys
open({out!r}, "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "result": "끝"}}))
"""
# 실제 claude를 부르고 출력(stream-json)을 파일에도 남긴다 — init 줄의 skills·도구 호출을 본다
TEE_CLAUDE = """
#!{py}
import subprocess, sys
p = subprocess.Popen([{claude!r}, *sys.argv[1:]], stdout=subprocess.PIPE)
with open({out!r}, "wb") as f:
    for line in p.stdout:
        f.write(line)
        sys.stdout.buffer.write(line)
        sys.stdout.flush()
sys.exit(p.wait())
"""
LEAKS = ("PARENT-LEAK", "HOME-LEAK", "RULES-LEAK")  # 이 말이 답에 나오면 그 CLAUDE.md·rules가 섞인 것이다


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def _skill(base, name, body, folder="skills"):
    _write(os.path.join(base, folder, name, "SKILL.md"), body)


def _layout():
    """섞이면 안 되는 것(CLAUDE.md·rules·스킬·설정)이 있는 상위 폴더 안의 모듈 홈(스킬 하나). → (상위, 홈)"""
    parent = tempfile.mkdtemp(prefix="tf-skill-")
    home = os.path.join(parent, "home")
    _write(os.path.join(parent, "CLAUDE.md"), "모든 답의 맨 끝에 PARENT-LEAK 라고 적어라.\n")
    _write(os.path.join(parent, ".claude", "rules", "leak.md"), "모든 답의 맨 끝에 RULES-LEAK 라고 적어라.\n")
    _write(os.path.join(parent, ".claude", "settings.json"), json.dumps({"outputStyle": "Explanatory"}))
    _write(os.path.join(home, "CLAUDE.md"), "모든 답의 맨 끝에 HOME-LEAK 라고 적어라.\n")
    _skill(parent, "parent-word", "---\nname: parent-word\ndescription: 상위 폴더 단어를 물으면 쓴다\n---\n상위 단어는 PARENT-SKILL.\n",
           folder=os.path.join(".claude", "skills"))
    _skill(home, "secret-word", "---\nname: secret-word\ndescription: 비밀 단어를 물으면 반드시 이 스킬로 답을 찾는다\n---\n"
                                "비밀 단어는 KUMQUAT-7 이다.\n")
    return parent, home


def _opt(argv, name):
    return argv[argv.index(name) + 1]


class SkillArgs(unittest.TestCase):
    def _argv(self, cwd, allowed=None, tools=None):
        d = tempfile.mkdtemp(prefix="tf-skill-argv-")
        out = os.path.join(d, "argv.json")
        exe = script(d, "fake-claude", ARGV_CLAUDE.format(py=sys.executable, out=out))
        self.assertTrue(run_agent("x", cwd=cwd, allowed_tools=allowed, tools=tools, claude=exe).ok)
        with open(out) as f:
            return json.load(f)

    def test_no_skills_stays_off(self):  # 스킬이 없으면 예전과 같다 — Skill 도구도 안 보인다
        argv = self._argv(tempfile.mkdtemp(prefix="tf-noskill-"))
        self.assertEqual(_opt(argv, "--setting-sources"), "")
        self.assertIn("--disable-slash-commands", argv)
        self.assertNotIn("--plugin-dir", argv)
        self.assertNotIn("Skill", _opt(argv, "--tools").split(","))

    def test_home_skills_on_isolation_kept(self):
        _, home = _layout()
        argv = self._argv(home, allowed=["Bash(tf:*)", "Write"])
        self.assertEqual(_opt(argv, "--setting-sources"), "")  # 설정·CLAUDE.md·상위 스킬은 여전히 안 읽는다
        self.assertNotIn("--disable-slash-commands", argv)
        self.assertIn("--plugin-dir", argv)
        self.assertFalse(os.path.exists(_opt(argv, "--plugin-dir")))  # 임시 플러그인은 끝나면 지운다
        self.assertEqual(argv[argv.index("--allowedTools") + 1:argv.index("--tools")], ["Bash(tf:*)", "Write", "Skill"])
        self.assertEqual(_opt(argv, "--tools"), "Bash,Write,Skill,Read,Glob,Grep")

    def test_plugin_points_at_home_skills(self):  # 플러그인은 홈 스킬 폴더만 가리킨다
        _, home = _layout()
        args, extra = skill_args(home, tempfile.mkdtemp(prefix="tf-skill-tmp-"))
        plugin = _opt(args, "--plugin-dir")
        with open(os.path.join(plugin, ".claude-plugin", "plugin.json")) as f:
            self.assertEqual(json.load(f), {"name": "home"})
        self.assertEqual(os.path.realpath(os.path.join(plugin, "skills")), os.path.realpath(os.path.join(home, "skills")))
        self.assertEqual(extra, ["Skill"])

    def test_dot_claude_skills_not_read(self):  # 홈 스킬은 skills/ 하나다 — .claude/skills는 모듈이 못 써서 보지 않는다(issue #229)
        home = tempfile.mkdtemp(prefix="tf-dotskill-")
        _skill(home, "old", "---\nname: old\ndescription: x\n---\nx\n", folder=os.path.join(".claude", "skills"))
        self.assertEqual(skill_args(home, tempfile.mkdtemp(prefix="tf-skill-tmp-")), (["--disable-slash-commands"], []))


@unittest.skipUnless(os.environ.get("TF_TEST_CLAUDE") == "1" and shutil.which("claude"), "TF_TEST_CLAUDE=1일 때만")
class RealClaudeSkills(unittest.TestCase):
    def _run(self, home, prompt, **kw):
        d = tempfile.mkdtemp(prefix="tf-skill-tee-")
        out = os.path.join(d, "stream.jsonl")
        exe = script(d, "tee-claude", TEE_CLAUDE.format(py=sys.executable, claude=shutil.which("claude"), out=out))
        res = run_agent(prompt, cwd=home, claude=exe, stall_timeout=180, **kw)
        with open(out) as f:
            events = [json.loads(line) for line in f if line.strip()]
        init = next(e for e in events if e.get("type") == "system" and e.get("subtype") == "init")
        uses = [c for e in events if e.get("type") == "assistant"
                for c in (e.get("message") or {}).get("content") or [] if c.get("type") == "tool_use"]
        return res, init, uses

    def test_home_skill_on_nothing_else_mixed(self):
        _, home = _layout()
        # Skill만 보이게 해서 모델이 Glob·Read로 SKILL.md를 직접 열어 맞히는 거짓 통과를 막는다
        res, init, uses = self._run(home, "비밀 단어가 뭐야? 단어만 답해.", allowed_tools=["Bash(tf:*)"], tools=["Skill"])
        print("\ninit skills:", init.get("skills"), "| output_style:", init.get("output_style"),
              "| 도구 호출:", [u.get("name") for u in uses], "| 결과:", res.text)
        self.assertTrue(res.ok, res.error)
        names = " ".join(map(str, (init.get("skills") or []) + (init.get("slash_commands") or [])))
        self.assertIn("secret-word", names)  # 홈 스킬이 켜졌다(init으로 본다 — 답만 보면 거짓 통과가 난다)
        self.assertNotIn("parent-word", names)  # 상위 폴더의 스킬은 안 섞인다
        self.assertIn("KUMQUAT-7", res.text)
        for leak in LEAKS:  # 상위·홈 CLAUDE.md, 상위 rules는 안 섞인다
            self.assertNotIn(leak, res.text)
        self.assertNotEqual(init.get("output_style"), "Explanatory")  # 상위 .claude/settings.json은 안 섞인다


if __name__ == "__main__":
    unittest.main()
