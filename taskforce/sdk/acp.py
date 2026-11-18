"""codex·kimi·grok 공통 러너(issue #443) — agentport(ACP로 에이전트 CLI를 부르는 패키지)의 `run()`을 AgentResult로 옮긴다.

- agentport는 여기서만, 부를 때 불러온다 — 없거나 깨져도 claude·opencode 러너는 그대로 돈다.
- 각 에이전트는 agentport 격리 홈 `~/.agentport/<에이전트>`에서 돈다(인증 파일은 원래 홈에서 심볼릭 링크).
- agentport는 권한 요청을 모두 허용하고 허용 목록이 없다 — allowed_tools는 agent_module이 시작 전에 막는다.
- 한도에 걸리면 agentport가 준 failure·retry_after만 돌려준다. claude 공용 한도·사용량 파일에는 쓰지 않는다.
"""
import asyncio
import os
import shutil

from .claude import AgentResult, _env


def run_agent(name, exe, prompt, system_prompt="", cwd=None, model=None, stall_timeout=600, **profile):
    """name = agentport 프로필 이름(codex·kimi·grok), exe = 그 CLI(이름 또는 경로). profile은 프로필 옵션(effort 등)."""
    try:
        import agentport
    except Exception:  # noqa: BLE001 — import 실패도 설치 안 됨과 같게
        return AgentResult(failure="crash", error="agentport가 설치되지 않았어요")
    path = shutil.which(exe)
    if not path:
        return AgentResult(error=f"{name} CLI가 없어요", failure="crash")
    env, shim = _env()
    env["PATH"] = os.path.dirname(path) + os.pathsep + env["PATH"]  # 프로필이 PATH에서 찾는 CLI = exe
    agent = agentport.PROFILES[name](model=model, **profile)
    res = AgentResult(usage={"agent": name})
    try:
        asyncio.run(_collect(agentport.run(agent, prompt, cwd=cwd or os.getcwd(), system_prompt=system_prompt or None,
                                           env=env, stall_timeout=stall_timeout), res, name))
    finally:
        shutil.rmtree(shim, ignore_errors=True)
    return res


async def _collect(events, res, name):
    async for ev in events:
        if ev.session_id:
            res.session_id = ev.session_id
        if ev.kind == "usage" and ev.usage:  # 턴 중 usage_update(cost)와 턴 끝 응답(토큰)이 따로 온다 — 합친다
            u = ev.usage
            cost = u.get("cost")
            cost = cost.get("amount") if isinstance(cost, dict) else cost
            res.usage.update({k: v for k, v in (("input_tokens", u.get("input_tokens")),
                                                ("output_tokens", u.get("output_tokens")), ("cost_usd", cost))
                              if v is not None}, turns=1)
        elif ev.kind == "done":
            res.text, res.ok = ev.text, True
        elif ev.kind == "error":
            res.error = (ev.text or "")[-2000:]
            res.failure = ev.failure or "other"
            res.retry_after = ev.retry_after
            res.stalled = ev.failure == "stall"
