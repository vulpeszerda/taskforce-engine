import os
import re
import tempfile
import textwrap

from taskforce.core import Engine

# 테스트 엔진이 사람의 노드 목록(~/.config/taskforce/nodes.toml)에 올라가지 않게, 바깥 엔진의 TF_NODE도 물려받지 않게(issue #78)
os.environ["TASKFORCE_NODES"] = os.path.join(tempfile.mkdtemp(prefix="tf-nodes-"), "nodes.toml")
os.environ.pop("TF_NODE", None)
# tf await 안에서 테스트를 돌려도 테스트가 띄운 tf CLI가 await 프로세스 그룹을 끝내지 않게(issue #378)
os.environ.pop("TF_AWAIT", None)
# 테스트가 사람의 claude 사용량 한도 공용 파일(~/.cache/taskforce/claude-quota.json)을 읽거나 쓰지 않게(issue #149)
os.environ["TASKFORCE_CLAUDE_QUOTA"] = os.path.join(tempfile.mkdtemp(prefix="tf-quota-"), "claude-quota.json")
os.environ["TASKFORCE_CLAUDE_USAGE"] = os.path.join(tempfile.mkdtemp(prefix="tf-usage-"), "claude-usage.json")  # issue #186
os.environ["TASKFORCE_CLAUDE_SLOTS"] = tempfile.mkdtemp(prefix="tf-slots-")  # 기기 전체 Claude 세션 슬롯(issue #247)
os.environ["TASKFORCE_CLAUDE_SESSIONS"] = tempfile.mkdtemp(prefix="tf-sessions-")  # 이어 붙일 세션 기록(issue #259)


def rule_match(rule, cmd):
    """Claude Code의 `Bash(…)` 규칙 하나가 명령을 맞히나(실측 #518): 다른 `*`가 없을 때만 끝 `:*`가 "X 뒤에 공백·끝", `*`는 아무 글자."""
    pat = rule[len("Bash("):-1]
    if pat.endswith(":*") and "*" not in pat[:-2]:
        return re.fullmatch(re.escape(pat[:-2]) + r"( .*)?", cmd) is not None
    return re.fullmatch(re.escape(pat).replace(r"\*", ".*"), cmd) is not None


def project(instance=None):
    d = tempfile.mkdtemp(prefix="tf-")
    return d, Engine.init(d, instance=instance)


def module(root, mid, accepts=(), command=None, timers=(), schemas=None, mode="oneshot", concurrency=None):
    """테스트용 모듈 디렉터리와 module.toml을 만든다."""
    md = os.path.join(root, "modules", mid)
    os.makedirs(os.path.join(md, "schemas"), exist_ok=True)
    lines = ['interface = "taskforce/1"', f'id = "{mid}"', 'version = "0.1.0"', "", "[run]",
             f"command = {list(command or ['./run'])!r}".replace("'", '"'), f'mode = "{mode}"']
    if concurrency is not None:
        lines.append(f"concurrency = {concurrency}")
    lines.append("")
    for k in accepts:
        lines.append("[[accepts]]")
        lines.append(f'kind = "{k}"')
        if schemas and k in schemas:
            p = os.path.join(md, "schemas", f"{k}.json")
            with open(p, "w") as f:
                f.write(schemas[k])
            lines.append(f'schema = "schemas/{k}.json"')
        lines.append("")
    for name, every in timers:  # every 자리에 "cron:<식>"을 주면 cron 일정
        spec = f'cron = "{every[5:]}"' if every.startswith("cron:") else f'every = "{every}"'
        lines += ["[[timers]]", f'name = "{name}"', spec, ""]
    p = os.path.join(md, "module.toml")
    with open(p, "w") as f:
        f.write("\n".join(lines))
    return md, p


def playbook(pack):
    """코어 팩의 플레이북 전체 — MODULE.md와 스킬 skills/*/SKILL.md를 이어 붙인 글(issue #233)."""
    d = Engine.pack_path(pack)
    parts = [os.path.join(d, "MODULE.md")]
    skills = os.path.join(d, "skills")
    if os.path.isdir(skills):
        parts += [os.path.join(skills, n, "SKILL.md") for n in sorted(os.listdir(skills))]
    return "\n".join(Engine._read(p) for p in parts)


def script(md, name, body):
    p = os.path.join(md, name)
    with open(p, "w") as f:
        f.write(textwrap.dedent(body).lstrip())
    os.chmod(p, 0o755)
    return p
