"""모듈 홈의 프로젝트 스킬(.claude/skills) 켜기 — 격리는 유지(issue #210)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

from taskforce.sdk.claude import run_agent

from helpers import script

ARGV_CLAUDE = """
#!{py}
import json, sys
open({out!r}, "w").write(json.dumps(sys.argv[1:]))
print(json.dumps({{"type": "result", "result": "끝"}}))
"""
# 실제 claude를 부르고 출력(stream-json)을 파일에도 남긴다 — init 줄의 skills를 본다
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


def _skill(base, name, body):
    d = os.path.join(base, ".claude", "skills", name)
    os.makedirs(d)
    with open(os.path.join(d, "SKILL.md"), "w") as f:
        f.write(body)


def _layout():
    """상위 폴더(CLAUDE.md·스킬·설정이 있음) 안의 모듈 홈(스킬 하나). → (상위, 홈)"""
    parent = tempfile.mkdtemp(prefix="tf-skill-")
    home = os.path.join(parent, "home")
    os.makedirs(home)
    with open(os.path.join(parent, "CLAUDE.md"), "w") as f:
        f.write("모든 답의 맨 끝에 PARENT-LEAK 라고 적어라.\n")
    _skill(parent, "parent-word", "---\nname: parent-word\ndescription: 상위 폴더 단어를 물으면 쓴다\n---\n상위 단어는 PARENT-SKILL.\n")
    _skill(home, "secret-word", "---\nname: secret-word\ndescription: 비밀 단어를 물으면 반드시 이 스킬로 답을 찾는다\n---\n"
                                "비밀 단어는 KUMQUAT-7 이다.\n")
    return parent, home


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
        self.assertIn("--disable-slash-commands", argv)
        self.assertNotIn("--add-dir", argv)
        self.assertNotIn("Skill", argv[argv.index("--tools") + 1].split(","))

    def test_home_skills_on_isolation_kept(self):
        _, home = _layout()
        argv = self._argv(home, allowed=["Bash(tf:*)", "Write"])
        self.assertNotIn("--disable-slash-commands", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")  # 설정·CLAUDE.md는 계속 안 읽는다
        self.assertEqual(argv[argv.index("--add-dir") + 1], home)
        self.assertEqual(argv[argv.index("--allowedTools") + 1:argv.index("--tools")], ["Bash(tf:*)", "Write", "Skill"])
        self.assertEqual(argv[argv.index("--tools") + 1], "Bash,Write,Skill,Read,Glob,Grep")


@unittest.skipUnless(os.environ.get("TF_TEST_CLAUDE") == "1" and shutil.which("claude"), "TF_TEST_CLAUDE=1일 때만")
class RealClaudeSkills(unittest.TestCase):
    def test_home_skill_used_parent_not_mixed(self):
        _, home = _layout()
        d = tempfile.mkdtemp(prefix="tf-skill-tee-")
        out = os.path.join(d, "stream.jsonl")
        exe = script(d, "tee-claude", TEE_CLAUDE.format(py=sys.executable, claude=shutil.which("claude"), out=out))
        res = run_agent("비밀 단어가 뭐야? 단어만 답해.", cwd=home, claude=exe, stall_timeout=180)
        with open(out) as f:
            init = next(e for e in map(json.loads, f) if e.get("type") == "system" and e.get("subtype") == "init")
        print("init skills:", init.get("skills"), "| slash:", init.get("slash_commands"), "| 결과:", res.text)
        self.assertTrue(res.ok, res.error)
        self.assertIn("KUMQUAT-7", res.text)  # 홈의 스킬을 읽었다
        self.assertNotIn("PARENT-LEAK", res.text)  # 상위 CLAUDE.md는 안 섞인다
        names = " ".join(map(str, (init.get("skills") or []) + (init.get("slash_commands") or [])))
        self.assertIn("secret-word", names)
        self.assertNotIn("parent-word", names)  # 상위 폴더의 스킬도 안 섞인다


if __name__ == "__main__":
    unittest.main()
