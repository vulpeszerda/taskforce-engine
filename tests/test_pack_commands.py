"""코어 팩 플레이북·스킬에 적힌 명령 줄이 그 팩의 무인 실행 허용 목록에 맞는지(issue #530).

#526이 LN 플레이북에 팩 절대 경로로 스크립트를 부르게 적었다가 실제 실행에서 막혔다 — 스크립트 테스트는 통과했다.
허용 모양은 엔진 정의(`taskforce.sdk.claude`)를 그대로 쓰고, 규칙 맞추기는 `helpers.rule_match`(실측 #518)를 쓴다.
"""
import os
import re
import tomllib
import unittest

from taskforce.sdk.claude import DEFAULT_TOOLS, GIT_ALL, GIT_C_DENY, GIT_C_READ, with_read_only

from helpers import rule_match

PACKS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "taskforce", "packs")
COMMANDS = ("tf", "git", "gh", "python3")  # 이 단어로 시작하는 백틱만 명령으로 본다 — 경로·식별자·예시 출력은 거른다
# 일부러 "막히는 꼴"을 보여 주는 예시나, 인스턴스가 따로 허락해야 쓰는 명령은 그 줄에 이 표시를 둔다
MARK = "<!-- cmd-ok -->"


def pack_rules(pack):
    """그 팩이 무인 실행에서 받는 (허용, 거부) Bash 규칙 — `sdk.claude._run`과 같은 셈."""
    allowed = None
    p = os.path.join(PACKS, pack, "agent.toml")
    if os.path.isfile(p):
        with open(p, "rb") as f:
            allowed = tomllib.load(f).get("allowed_tools")
    allowed = allowed or DEFAULT_TOOLS
    full = with_read_only(allowed)
    deny = GIT_C_DENY if set(GIT_C_READ) & set(full) and not set(GIT_ALL) & set(allowed) else []
    return [t for t in full if t.startswith("Bash(")], deny


def commands(path):
    """(줄 번호, 명령) — 백틱 안에서 COMMANDS 단어로 시작하는 것. MARK가 있는 줄은 뺀다."""
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if MARK in line:
                continue
            for m in re.finditer(r"(?<!`)`([^`\n]+)`(?!`)", line):
                cmd = m.group(1).strip()
                if cmd.split(" ", 1)[0] in COMMANDS:
                    yield n, cmd


def allowed(cmd, rules, deny):
    return any(rule_match(r, cmd) for r in rules) and not any(rule_match(r, cmd) for r in deny)


class PackCommands(unittest.TestCase):
    def test_pack_commands_allowed(self):
        bad = []
        for pack in sorted(os.listdir(PACKS)):
            if not os.path.isdir(os.path.join(PACKS, pack)):
                continue
            rules, deny = pack_rules(pack)
            for root, _, files in os.walk(os.path.join(PACKS, pack)):
                for name in files:
                    if name != "MODULE.md" and not (name.endswith(".md") and "skills" in root):
                        continue
                    path = os.path.join(root, name)
                    bad += [f"{os.path.relpath(path, PACKS)}:{n}: {cmd}" for n, cmd in commands(path)
                            if not allowed(cmd, rules, deny)]
        self.assertEqual(bad, [], "무인 실행 허용 목록에 맞지 않는 명령 줄(일부러면 그 줄에 " + MARK + "):\n" + "\n".join(bad))

    def test_catches_absolute_pack_path(self):  # #526의 꼴은 잡고, #528이 고친 꼴은 통과한다
        rules, deny = pack_rules("LN")
        self.assertFalse(allowed("python3 /x/site-packages/taskforce/packs/LN/tools/gate-resync.py a", rules, deny))
        self.assertTrue(allowed("python3 tools/gate-resync.py a", rules, deny))
        self.assertTrue(allowed("git -C work/x log --oneline -3", rules, deny))
        self.assertFalse(allowed("git -C work/x push", rules, deny))


if __name__ == "__main__":
    unittest.main()
