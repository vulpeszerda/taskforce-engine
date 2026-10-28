"""스크립트 모듈 템플릿 — claude를 쓰지 않는 모듈의 최소 틀(엔진 issue #98).

- 받은 kind는 handle()에서 처리한다.
- improve(개선 제안)는 판단하지 않고 CHARTER.md의 `코드 담당:`에게 improve로 넘긴 뒤 자기 티켓은 done 한다(MODULES 0-2).
"""
import json
import re
import sys

from taskforce.client import APIError, Client

CHARTER = "CHARTER.md"
OWNER = re.compile(r"^\s*-?\s*코드 담당\s*:\s*(/\S+)", re.MULTILINE)


def owner():
    """CHARTER.md에 적힌 코드 담당 주소(예: /DV)."""
    with open(CHARTER, encoding="utf-8") as f:
        m = OWNER.search(f.read())
    if not m:
        raise RuntimeError(f"{CHARTER}에 '코드 담당: /<모듈>' 줄이 없어요")
    return m.group(1)


def forward_improve(c, t):
    """개선 제안을 코드 담당에게 넘긴다 — 같은 title·body·data, 근거로 원래 티켓을 refs에."""
    to = owner()
    tid = c.call("send", to=to, kind="improve", title=t["title"], body=t["body"], data=t.get("data") or {},
                 refs=[t["id"]])
    return f"코드 담당 {to}에 넘김({tid})"


def handle(c, t):
    """받은 kind를 처리하고 결과 한 줄을 돌려준다. 여기를 채운다."""
    raise RuntimeError(f"처리하지 않는 종류예요: {t['kind']}")


def main():
    c = Client()
    failed = False
    while True:
        t = c.call("next")
        if not t:
            break
        c.call("take", id=t["id"])
        try:
            result = forward_improve(c, t) if t["kind"] == "improve" else handle(c, t)
            c.call("done", id=t["id"], result=result)
        except (RuntimeError, APIError, OSError, ValueError) as ex:
            failed = True
            c.call("drop", id=t["id"], reason=f"실패: {ex}")
    print(json.dumps({"note": "실패 있음" if failed else "끝"}, ensure_ascii=False))
    return 1 if failed else 0  # 실패는 종료 코드로 알린다


if __name__ == "__main__":
    sys.exit(main())
