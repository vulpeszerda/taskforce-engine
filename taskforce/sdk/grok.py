"""grok 러너(issue #236·#443) — claude.run_agent와 같은 이름·인자로 agentport `Grok` 프로필(`grok agent stdio`)을 부른다.

공통 처리(격리 홈·실패 분류·allowed_tools를 못 받는 이유)는 acp.py. `tools`·`allowed_tools`는 받기만 하고 쓰지 않는다 —
홈 skills/ 목록은 agent_module이 시스템 프롬프트에 붙인다(issue #320).
API 키는 모듈의 `[run] secrets`로 엔진이 환경 변수에 넣어 준다 — 여기서는 하는 일이 없다.
"""
from . import acp


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              grok="grok", tools=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다."""
    return acp.run_agent("grok", grok, prompt, system_prompt, cwd, model, stall_timeout)
