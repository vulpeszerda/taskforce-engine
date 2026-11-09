"""headless grok 러너(issue #236) — claude.run_agent와 같은 이름·인자로 grok 전용 CLI를 부른다.

실측 전: 실제 CLI로 아직 확인하지 않았다. 아래 명령 모양(`--prompt`·`--directory`·`--model`)과 출력 모양
(JSON 줄 — `role: assistant`의 `content`가 답, `usage`가 있으면 사용량)은 실측 issue에서 맞춘다.
- 시스템 프롬프트 옵션이 없어 `시스템 프롬프트 + "\\n\\n---\\n\\n" + 프롬프트`를 한 메시지로 넘긴다.
- 명령 허용 목록을 줄 수 없어 allowed_tools는 agent_module이 시작 전에 막는다. `tools`는 쓰지 않고,
  홈 skills/ 목록은 agent_module이 시스템 프롬프트에 붙인다(issue #320).
- API 키는 모듈의 `[run] secrets`로 엔진이 환경 변수에 넣어 준다 — 여기서는 하는 일이 없다.
- 한도에 걸리면 retry_after만 돌려준다. claude 공용 한도·사용량 파일에는 쓰지 않는다(grok 한도로 claude 모듈이 쉬지 않게).
"""
import json
import os
import shutil

from .claude import AgentResult, _env, classify, retry_after, stream


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              grok="grok", tools=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다."""
    exe = shutil.which(grok)
    if not exe:
        return AgentResult(error="grok CLI가 없어요", failure="crash")
    cwd = cwd or os.getcwd()
    env, shim = _env()
    text = system_prompt + "\n\n---\n\n" + prompt if system_prompt else prompt
    cmd = [exe, "--prompt", text, "--directory", cwd]
    if model:
        cmd += ["--model", model]
    res = AgentResult(usage={"agent": "grok"})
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
    if ev.get("role") == "assistant" and isinstance(ev.get("content"), str) and ev["content"]:
        res.text = ev["content"]
    u = ev.get("usage")
    if isinstance(u, dict):
        res.usage = {"agent": "grok", "input_tokens": u.get("input_tokens", u.get("prompt_tokens")),
                     "output_tokens": u.get("output_tokens", u.get("completion_tokens")),
                     "cost_usd": u.get("cost_usd"), "turns": u.get("turns")}
