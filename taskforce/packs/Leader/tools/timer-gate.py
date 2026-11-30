"""Leader 정기 일정 사전 확인(agent.toml [gates] — tf issue #310, AU audit-gate.py와 같은 방식).

할 일 없는 날에 claude를 띄우지 않는다. 종료 코드 0 → 엔진이 claude 없이 done.
- sweep · daily-report: 지난 같은 일정 티켓 뒤 남이 만든 티켓·module.* 사건·실패한 실행이 모두 없으면 0.
  (@timer와 나 자신이 만든 티켓은 뺀다 — 내 보고·다른 모듈의 정기 일정이 서로를 깨우지 않게)
  사용량 한도로 쉰 기록(module.backoff·backoff_ended 사건, 종료 코드 75 실행)도 새 일로 세지 않는다(issue #481).
- usage-report: 전날(지역 시각 자정~자정) 사용량이 있는 실행이 usage-report 자신 말고 없으면 0.
그 밖(근거 있음, @timer가 아님, 무엇이든 확실하지 않음)은 0이 아닌 코드 → claude가 평소대로 한다.
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta

LIMIT = 10000
LOOKBACK = timedelta(days=8)  # 지난 같은 일정 티켓을 찾는 범위 — 없으면 claude에게
NOISE_TYPES = ("module.backoff", "module.backoff_ended")  # 한도로 쉰 기록 — 새 일이 아니다(AU audit-gate.py와 같음)
TRANSIENT_EXIT = 75  # 엔진 runner.TEMPFAIL — 일시 실패는 실패로 세지 않는다


def tf(*args):
    return json.loads(subprocess.run(["tf", "observe", *args], capture_output=True, text=True, timeout=120,
                                     check=True).stdout)


def observe(since, typ):
    evs = tf("--since", since, "--type", typ, "--limit", str(LIMIT))
    if len(evs) >= LIMIT:  # 잘렸을 수 있다 — 확실하지 않으면 claude에게
        raise RuntimeError(f"{typ} {len(evs)}건 — 상한에 닿음")
    return evs


def ts(s):
    return datetime.fromisoformat(s).astimezone()


def quiet_since_last(t, at, me):
    created = observe((ts(at) - LOOKBACK).isoformat(), "ticket.created")
    prev = [e for e in created if e.get("from") == "@timer" and e.get("to") == me and e.get("kind") == t["kind"]
            and e.get("ticket") != t["id"] and ts(e["at"]) <= ts(at)]
    if not prev:
        raise RuntimeError(f"지난 {t['kind']} 티켓을 못 찾음({LOOKBACK.days}일 안)")
    since = max(prev, key=lambda e: ts(e["at"]))["at"]
    s = ts(since)
    tickets = [e for e in created if ts(e["at"]) > s and e.get("from") not in ("@timer", me)]
    modules = [e for e in observe(since, "module.") if ts(e["at"]) > s and e.get("type") not in NOISE_TYPES]
    failed = [e for e in observe(since, "run.ended") if ts(e["at"]) > s
              and e.get("exit_code") not in (0, TRANSIENT_EXIT)]
    if tickets or modules or failed:
        print(f"새 일 있음(since {since}): 티켓 {[e.get('ticket') for e in tickets]} · "
              f"module.* {[e.get('type') for e in modules]} · 실패 실행 {[(e.get('run'), e.get('exit_code')) for e in failed]}")
        return False
    print(f"새 일 없음 — 지난 {t['kind']}({since}) 뒤 남이 만든 티켓·module.* 사건·실패한 실행 0건. claude 실행 없음")
    return True


def quiet_yesterday(at):
    until = ts(at).replace(hour=0, minute=0, second=0, microsecond=0)
    since = until - timedelta(days=1)
    u = tf("--usage", "--since", since.isoformat(), "--until", until.isoformat(), "--limit", str(LIMIT))
    groups = u.get("tickets") or []
    if len(groups) >= LIMIT:
        raise RuntimeError(f"사용량 티켓 {len(groups)}개 — 상한에 닿음")
    used = [g for g in groups if g.get("kind") != "usage-report" and (g.get("turns") or g.get("cost_usd"))]
    if used:
        print(f"전날({since.date()}) 사용량 있음: {[g.get('ticket') or g.get('to') for g in used[:10]]}")
        return False
    print(f"전날({since.date()}) 사용량 없음(usage-report 자신 빼고) — 보고할 것 없음. claude 실행 없음")
    return True


def main():
    t = json.load(sys.stdin)
    if t.get("from_addr") != "@timer":
        print(f"from_addr {t.get('from_addr')} — @timer가 아님")
        return 1
    at = (t.get("data") or {}).get("scheduled_at")
    if not at:
        print("data.scheduled_at 없음")
        return 1
    if t.get("kind") == "usage-report":
        return 0 if quiet_yesterday(at) else 1
    if t.get("kind") in ("sweep", "daily-report"):
        return 0 if quiet_since_last(t, at, os.environ.get("TF_ADDR", "/Leader")) else 1
    print(f"모르는 종류 {t.get('kind')}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
