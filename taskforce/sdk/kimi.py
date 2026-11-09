"""headless kimi 러너(issue #320) — claude.run_agent와 같은 이름·인자로 Moonshot Kimi Code CLI(`kimi -p`)를 부른다.

실측 전: 실제 CLI로 아직 확인하지 않았다. 아래 명령 모양(`-p`·`--auto`·`--output-format stream-json`·`-m`·`--skills-dir`)과
출력 모양(JSON 줄 — `role: assistant`의 `content`가 답(글 또는 `{"type": "text", "text": …}` 조각 목록), `usage`가 있으면 사용량)은
실측 issue에서 맞춘다.
- 인증은 이 Mac의 `kimi login`(`~/.kimi-code`)을 쓴다.
- 시스템 프롬프트는 `시스템 프롬프트 + "\\n\\n---\\n\\n" + 프롬프트`를 한 메시지로 넘긴다(`--agent-file` 형식은 실측 issue에서 본다).
- 홈의 skills/는 `--skills-dir`로 넘긴다. `--auto`라 명령 허용 목록을 줄 수 없어 allowed_tools는 agent_module이 시작 전에 막는다.
- 한도에 걸리면 retry_after만 돌려준다. claude 공용 한도·사용량 파일에는 쓰지 않는다.
"""
import json
import os
import shutil

from .claude import AgentResult, _env, classify, retry_after, stream


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              kimi="kimi", tools=None, skills_dir=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다."""
    exe = shutil.which(kimi)
    if not exe:
        return AgentResult(error="kimi CLI가 없어요", failure="crash")
    cwd = cwd or os.getcwd()
    env, shim = _env()
    text = system_prompt + "\n\n---\n\n" + prompt if system_prompt else prompt
    cmd = [exe, "-p", text, "--auto", "--output-format", "stream-json"]
    if model:
        cmd += ["-m", model]
    if skills_dir:
        cmd += ["--skills-dir", skills_dir]
    res = AgentResult(usage={"agent": "kimi"})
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
    if ev.get("role") == "assistant":
        c = ev.get("content")
        if isinstance(c, list):
            c = "".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
        if isinstance(c, str) and c:
            res.text = c
    u = ev.get("usage")
    if isinstance(u, dict):
        res.usage = {"agent": "kimi", "input_tokens": u.get("input_tokens", u.get("prompt_tokens")),
                     "output_tokens": u.get("output_tokens", u.get("completion_tokens")),
                     "cost_usd": u.get("cost_usd"), "turns": (res.usage.get("turns") or 0) + 1}
