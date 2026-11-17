"""headless codex 러너(issue #237) — claude.run_agent와 같은 이름·인자로 OpenAI codex CLI(`codex exec`)를 부른다.

실측 전: 실제 CLI로 아직 확인하지 않았다. 아래 명령 모양과 출력 모양(JSON 줄 — `item.completed`의
`agent_message` 글이 답, `turn.completed`의 `usage`가 사용량, `error`·`turn.failed`가 에러)은 실측 issue에서 맞춘다.
- 인증은 이 Mac의 ChatGPT 구독 로그인(`~/.codex`)을 쓴다 — CODEX_HOME은 바꾸지 않는다(사람 결정 UP-47).
- 시스템 프롬프트 옵션이 없어 `시스템 프롬프트 + "\\n\\n---\\n\\n" + 프롬프트`를 한 메시지로 넘긴다.
- 격리: `project_doc_max_bytes=0`으로 위 폴더·전역의 AGENTS.md를 읽지 않게 한다. 샌드박스는 홈 쓰기만 열고,
  `tf`가 엔진 API(로컬 HTTP)에 닿도록 네트워크를 연다. 셸을 `tf`로만 묶는지는 실측 issue에서 본다.
- 명령 허용 목록을 줄 수 없어 allowed_tools는 agent_module이 시작 전에 막는다. `tools`는 쓰지 않고,
  홈 skills/ 목록은 agent_module이 시스템 프롬프트에 붙인다(issue #320).
- 한도에 걸리면 retry_after만 돌려준다. claude 공용 한도·사용량 파일에는 쓰지 않는다.
"""
import json
import os
import shutil

from .claude import AgentResult, _env, classify, retry_after, stream


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              codex="codex", tools=None, effort=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다.
    effort = model_reasoning_effort 단계(issue #432 — Moonlet 세션 엔진이 쓰는 모양, tf에서는 실측 전)."""
    exe = shutil.which(codex)
    if not exe:
        return AgentResult(error="codex CLI가 없어요", failure="crash")
    cwd = cwd or os.getcwd()
    env, shim = _env()
    text = system_prompt + "\n\n---\n\n" + prompt if system_prompt else prompt
    cmd = [exe, "exec", "--json", "--cd", cwd, "--skip-git-repo-check", "--sandbox", "workspace-write",
           "-c", "sandbox_workspace_write.network_access=true", "-c", "project_doc_max_bytes=0"]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["-c", f'model_reasoning_effort="{effort}"']
    cmd.append(text)
    res = AgentResult(usage={"agent": "codex"})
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
    item = ev.get("item")
    if ev.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message" \
            and isinstance(item.get("text"), str) and item["text"]:
        res.text = item["text"]
    elif ev.get("type") == "turn.completed" and isinstance(ev.get("usage"), dict):
        u = ev["usage"]
        res.usage = {"agent": "codex", "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                     "cost_usd": None, "turns": (res.usage.get("turns") or 0) + 1}
    elif ev.get("type") in ("error", "turn.failed"):
        err = ev.get("error") if isinstance(ev.get("error"), dict) else ev
        res.error = str(err.get("message") or "")[-2000:]
