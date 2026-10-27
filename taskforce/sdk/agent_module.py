"""claude 에이전트 모듈 템플릿 — 매니페스트의 command로 쓴다: [python, "-m", "taskforce.sdk.agent_module"]

모듈 루트의 MODULE.md = 역할 프롬프트. 선택으로 agent.toml:
  allowed_tools = ["Bash(tf:*)", "Bash(gh issue:*)", "Read", "Write"]   # 기본은 tf + 파일 도구
  model = "sonnet"
  stall = "10m"
실행 한 번에 티켓 하나:
  next → take → 에이전트에게 티켓과 tf 사용법을 주고 실행 → 에이전트가 tf로 done/drop/send(블로커)를 직접 한다.
에이전트가 끝내지 못하면 그대로 두고 종료 — 엔진이 내려놓는다(정상 종료) 또는 실패로 센다(비정상).
실행 요약(stdout 마지막 줄)에 사용량을 싣는다(T-0061, DATA 4절).
"""
import json
import os
import sys
import tomllib

from ..client import Client
from .claude import run_agent

TF_GUIDE = """
## 일하는 법 (taskforce 모듈)
너는 taskforce 플랫폼의 모듈이다. 바깥과 통하는 길은 `tf` 명령뿐이다(Bash로 실행).
- 끝내기: tf done <티켓ID> "<결과 요약>"
- 못 하면 이유와 함께: tf drop <티켓ID> "<이유>"
- 남의 도움이 필요하면 새 티켓을 만들어 지금 티켓의 블로커로 건다: tf send <주소> <종류> '<JSON body>' --blocks <티켓ID>
  그런 다음 이 실행을 끝낸다. 결과가 오면 같은 티켓이 다시 너에게 오고, log의 blocker_resolved에 결과가 있다.
- 다른 모듈 목록과 받는 종류: tf dir
- 판단이 위임 범위를 넘으면 Leader에게 decision 티켓을 보낸다.
반드시 이 티켓을 done 하거나 drop 하거나 블로커를 걸고 끝내라.
"""


def main():
    root = os.environ.get("TF_MODULE_ROOT") or os.getcwd()
    role = ""
    p = os.path.join(root, "MODULE.md")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            role = f.read()
    conf = {}
    ap = os.path.join(root, "agent.toml")
    if os.path.exists(ap):
        with open(ap, "rb") as f:
            conf = tomllib.load(f)
    from ..manifest import parse_duration
    c = Client()
    t = c.call("next")
    if not t:
        print(json.dumps({"handled": [], "note": "할 일 없음"}))
        return 0
    c.call("take", id=t["id"])
    view = {k: t[k] for k in ("id", "from_addr", "kind", "priority", "body", "trace", "log", "refs", "attachments")}
    prompt = (f"다음 티켓을 처리해라.\n\n```json\n{json.dumps(view, ensure_ascii=False, indent=2)}\n```\n"
              f"내 주소는 {os.environ.get('TF_ADDR')}이다.")
    res = run_agent(prompt, system_prompt=role + "\n" + TF_GUIDE, cwd=os.environ.get("TF_HOME"),
                    allowed_tools=conf.get("allowed_tools"),
                    model=conf.get("model") or os.environ.get("TF_AGENT_MODEL"),
                    stall_timeout=parse_duration(conf["stall"]) if conf.get("stall")
                    else float(os.environ.get("TF_AGENT_STALL", 600)))
    print(json.dumps({"handled": [t["id"]], "note": (res.text or res.error)[:200], "usage": res.usage,
                      "stalled": res.stalled}, ensure_ascii=False))
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
