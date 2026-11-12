"""AR 성장 점검 사전 확인(agent.toml [gates] — issue #397, Leader timer-gate.py의 quiet_since_last와 같은 방식).

무엇을 볼지는 AR이 정한다 — 게이트는 신호를 미리 거르지 않는다. 종료 코드 0 → 엔진이 claude 없이 done.
- 지난 growth-check 타이머 티켓 뒤로 새 티켓(이번 점검 티켓 자신 빼고)도, 끝난 실행(내 실행 빼고 — 지난 점검의 실행)도 없으면 0.
그 밖(일 있음, @timer가 아님, 지난 점검을 못 찾음, 상한에 닿음, 무엇이든 확실하지 않음)은 0이 아닌 코드 → claude가 점검한다.
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta

LIMIT = 10000
LOOKBACK = timedelta(days=15)  # 지난 점검(주 1회)을 찾는 범위 — 없으면 claude에게


def observe(since, typ):
    evs = json.loads(subprocess.run(["tf", "observe", "--since", since, "--type", typ, "--limit", str(LIMIT)],
                                    capture_output=True, text=True, timeout=120, check=True).stdout)
    if len(evs) >= LIMIT:  # 잘렸을 수 있다 — 확실하지 않으면 claude에게
        raise RuntimeError(f"{typ} {len(evs)}건 — 상한에 닿음")
    return evs


def ts(s):
    return datetime.fromisoformat(s).astimezone()


def main():
    t = json.load(sys.stdin)
    if t.get("from_addr") != "@timer":
        print(f"from_addr {t.get('from_addr')} — @timer가 아님")
        return 1
    at = (t.get("data") or {}).get("scheduled_at")
    if not at:
        print("data.scheduled_at 없음")
        return 1
    me = os.environ.get("TF_ADDR", "/AR")
    created = observe((ts(at) - LOOKBACK).isoformat(), "ticket.created")
    prev = [e for e in created if e.get("from") == "@timer" and e.get("to") == me and e.get("kind") == t["kind"]
            and e.get("ticket") != t["id"] and ts(e["at"]) <= ts(at)]
    if not prev:
        print(f"지난 {t['kind']} 티켓을 못 찾음({LOOKBACK.days}일 안)")
        return 1
    since = max(prev, key=lambda e: ts(e["at"]))["at"]
    s = ts(since)
    tickets = [e for e in created if ts(e["at"]) > s and e.get("ticket") != t["id"]]
    runs = [e for e in observe(since, "run.ended") if ts(e["at"]) > s and e.get("module") != me.lstrip("/")]
    if tickets or runs:
        print(f"처리된 일 있음(since {since}): 새 티켓 {len(tickets)}건 · 끝난 실행 {len(runs)}건 — AR이 점검한다")
        return 1
    print(f"처리된 일 없음 — 지난 {t['kind']}({since}) 뒤 새 티켓·끝난 실행 0건. claude 실행 없음")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
