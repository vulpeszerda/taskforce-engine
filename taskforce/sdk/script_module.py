"""스크립트 모듈 템플릿(issue #330) — claude 없이 티켓을 함수 호출처럼 처리한다.

LLM이 없는 모듈은 자연어를 못 읽는다. 그래서 맡기는 쪽(LLM)이 요구사항을 정해진 `data`로 바꿔 보내고,
이 모듈은 아는 `op`만 실행해 정해진 형식으로 돌려준다. 해석·판단은 늘 맡기는 쪽이 한다.

쓰는 법 — 모듈 홈의 run.py:

    from taskforce.sdk.script_module import serve, sh

    def gradle(data):  # data는 받는 종류의 스키마로 엔진이 이미 검사했다(op·sha·tasks …)
        r = sh(["./gradlew", *data["tasks"]], cwd=data["worktree"], timeout=data.get("timeout", 1800))
        return dict(r, ok=r["exit"] == 0)

    serve({"gradle": gradle})

module.toml: `[run] command = ["python3", "run.py"]` · `concurrency`가 곧 줄(동시 실행 수)이다 ·
`[[accepts]]`마다 스키마(object, required에 op)를 둔다 — 스키마가 틀린 요청은 엔진이 보낼 때 거절한다.
- 다시 돌려도 같아야 한다: 엔진이 재시작되면 하던 티켓을 다시 돌린다. 요청에 커밋 SHA를 받아 그 커밋에서 돌리고,
  출력 폴더는 티켓마다 따로 쓴다.
- 결과: done(ok가 거짓이면 drop) 결과의 첫 줄은 요약, 그 아래 ```json``` 블록에 op가 돌려준 값.
  맡긴 쪽은 깨어나 log의 blocker_resolved에서 읽는다.
"""
import json
import subprocess
import time
import traceback

from ..client import Client

TAIL = 40  # log_tail 줄 수


def sh(cmd, cwd=None, timeout=1800):
    """명령 하나를 제한 시간 안에 돌려 {exit, run_s, log_tail}(stdout+stderr 끝 TAIL줄). 시간을 넘기면 exit = None."""
    start = time.monotonic()
    try:
        p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=timeout)
        code, out = p.returncode, p.stdout
    except subprocess.TimeoutExpired as ex:
        code, out = None, (ex.stdout or b"") + f"\n제한 시간 {timeout}초를 넘겨 끊었어요".encode()
    lines = out.decode("utf-8", "replace").rstrip().splitlines()
    return {"exit": code, "run_s": round(time.monotonic() - start), "log_tail": "\n".join(lines[-TAIL:])}


def handle(c, t, ops):
    """티켓 하나 — 모르는 op·예외·ok 거짓이면 이유와 함께 drop, 아니면 done."""
    data = t.get("data") or {}
    op = data.get("op")
    if op not in ops:
        return c.call("drop", id=t["id"], reason=f"모르는 op {op!r}예요 — 받는 op: {sorted(ops)}")
    try:
        out = ops[op](data)
    except Exception:
        return c.call("drop", id=t["id"], reason=f"op {op} 실행 중 오류:\n```\n{traceback.format_exc()[-2000:]}\n```")
    ok = out.get("ok", True) if isinstance(out, dict) else True
    text = f"op {op} {'성공' if ok else '실패'}\n\n```json\n{json.dumps(out, ensure_ascii=False, indent=1)}\n```"
    return c.call("done", id=t["id"], result=text) if ok else c.call("drop", id=t["id"], reason=text)


def serve(ops, client=None):
    """꺼낼 티켓이 없을 때까지 하나씩 처리한다(oneshot) — 동시 실행 수는 module.toml [run] concurrency."""
    c = client or Client()
    while t := c.call("claim"):
        handle(c, t, ops)
    return 0
