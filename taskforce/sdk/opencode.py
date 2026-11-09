"""headless opencode 러너(issue #237) — claude.run_agent와 같은 이름·인자로 opencode CLI(`opencode run`)를 부른다.

실측 전: 실제 CLI로 아직 확인하지 않았다. 아래 명령 모양과 출력 모양(JSON 줄 — `text`의 `part.text`가 답,
`step_finish`의 `part.tokens`·`part.cost`가 사용량, `error`가 에러)은 실측 issue에서 맞춘다.
- 모델은 `<회사>/<모델>`(예: `openai/gpt-5`) 그대로 `--model`에 넘긴다. 그 회사의 API 키는 `[run] secrets`로 받는다.
- 권한 설정은 실행마다 `OPENCODE_CONFIG_CONTENT`로 넘기고 홈에 파일로 남기지 않는다. 기본은 셸 `tf *`만·파일 편집 허용,
  agent.toml `allowed_tools`가 있으면 `permission`이 그것을 옮긴다(issue #320). `tools`(claude에 보일 도구)는 쓰지 않는다.
  claude 지시 파일(CLAUDE.md·skills)을 읽는 호환 기능은 끈다. 위 폴더·전역의 AGENTS.md가 섞이는지는 실측 issue에서 본다.
- 시스템 프롬프트 옵션이 없어 `시스템 프롬프트 + "\\n\\n---\\n\\n" + 프롬프트`를 한 메시지로 넘긴다(홈 skills/ 목록은 agent_module이 붙인다).
- 한도에 걸리면 retry_after만 돌려준다. claude 공용 한도·사용량 파일에는 쓰지 않는다.
"""
import json
import os
import shutil

from .claude import AgentResult, _env, classify, retry_after, stream

CONFIG = {"permission": {"bash": {"*": "deny", "tf *": "allow"}, "edit": "allow", "webfetch": "deny"}}


def permission(allowed_tools):
    """claude 식 allowed_tools → opencode `permission`(issue #320). `Bash(gh issue:*)` → `gh issue *`, `Bash(<명령>)` → 그 명령,
    `Bash` → 모든 셸. Write·Edit가 있어야 편집, WebFetch가 있어야 웹. 읽기는 opencode가 늘 허용, 그 밖의 도구 이름은 옮길 곳이 없다."""
    if not allowed_tools:
        return CONFIG["permission"]
    bash = {"*": "deny"}
    for t in allowed_tools:
        name, _, arg = t.partition("(")
        if name.strip() != "Bash":
            continue
        arg = arg.rstrip(")").strip()
        pat = "*" if arg in ("", "*") else arg[:-2].rstrip() + " *" if arg.endswith(":*") else arg
        bash[pat] = "allow"
    names = {t.split("(", 1)[0].strip() for t in allowed_tools}
    return {"bash": bash, "edit": "allow" if names & {"Write", "Edit"} else "deny",
            "webfetch": "allow" if "WebFetch" in names else "deny"}


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              opencode="opencode", tools=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다."""
    exe = shutil.which(opencode)
    if not exe:
        return AgentResult(error="opencode CLI가 없어요", failure="crash")
    cwd = cwd or os.getcwd()
    env, shim = _env()
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"permission": permission(allowed_tools)})
    env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
    text = system_prompt + "\n\n---\n\n" + prompt if system_prompt else prompt
    cmd = [exe, "run", "--format", "json"]
    if model:
        cmd += ["--model", model]
    cmd.append(text)
    res = AgentResult(usage={"agent": "opencode"})
    try:
        stream(cmd, cwd, env, res, _consume, stall_timeout)
        if res.exit_code == 0 and not res.stalled and res.text:
            res.ok = True
            res.error = ""
        res.failure = classify(res)
        if res.failure == "quota":
            res.retry_after = retry_after(res.error or res.text)
    finally:
        shutil.rmtree(shim, ignore_errors=True)
    return res


def _consume(line, res):
    try:
        ev = json.loads(line)
    except ValueError:
        return
    if not isinstance(ev, dict):
        return
    part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
    if ev.get("type") == "text" and isinstance(part.get("text"), str) and part["text"]:
        res.text = part["text"]
    elif ev.get("type") == "step_finish" and isinstance(part.get("tokens"), dict):
        u, t = res.usage, part["tokens"]
        res.usage = {"agent": "opencode", "input_tokens": (u.get("input_tokens") or 0) + (t.get("input") or 0),
                     "output_tokens": (u.get("output_tokens") or 0) + (t.get("output") or 0),
                     "cost_usd": (u.get("cost_usd") or 0) + (part.get("cost") or 0), "turns": (u.get("turns") or 0) + 1}
    elif ev.get("type") == "error":
        err = ev.get("error")
        res.error = (json.dumps(err, ensure_ascii=False) if isinstance(err, dict) else str(err or ""))[-2000:]
