"""Leader 정기 일정 사전 확인(agent.toml [gates] — tf issue #310, AU audit-gate.py와 같은 방식).

할 일 없는 날에 claude를 띄우지 않는다. 종료 코드 0 → 엔진이 claude 없이 done.
- daily-report: 지난 같은 일정 티켓 뒤 남이 만든 티켓·module.* 사건·실패한 실행이 모두 없으면 0.
  (@timer와 나 자신이 만든 티켓은 뺀다 — 내 보고·다른 모듈의 정기 일정이 서로를 깨우지 않게)
  사용량 한도로 쉰 기록(module.backoff·backoff_ended 사건, 종료 코드 75 실행)도 새 일로 세지 않는다(issue #481).
- sweep: 손볼 티켓이 지금 없으면 0 — 새 일이 아니라 안 끝난 티켓의 상태를 본다(issue #551, 조건은 sweep_reasons).
- usage-report: 전날(지역 시각 자정~자정) 사용량이 있는 실행이 usage-report 자신 말고 없으면 0.
그 밖(근거 있음, @timer가 아님, 무엇이든 확실하지 않음)은 0이 아닌 코드 → claude가 평소대로 한다.
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta

LIMIT = 10000
LOOKBACK = timedelta(days=8)  # 지난 같은 일정 티켓을 찾는 범위 — 없으면 claude에게
NOISE_TYPES = ("module.backoff", "module.backoff_ended")  # 한도로 쉰 기록 — 새 일이 아니다(AU audit-gate.py와 같음)
TRANSIENT_EXIT = 75  # 엔진 runner.TEMPFAIL — 일시 실패는 실패로 세지 않는다
STUCK = timedelta(hours=24)  # 상태가 이만큼 그대로면 멈춘 티켓으로 본다
TERMINAL = ("done", "dropped", "cancelled")


def tf(*args, cmd="observe"):
    return json.loads(subprocess.run(["tf", cmd, *args], capture_output=True, text=True, timeout=120,
                                     check=True).stdout)


def history(typ):
    """남아 있는 관찰 기록 전부 — 오래된 안 끝난 티켓도 찾게 기간·상한을 두지 않는다."""
    return tf("--type", typ, "--limit", str(10 ** 9))


def observe(since, typ):
    evs = tf("--since", since, "--type", typ, "--limit", str(LIMIT))
    if len(evs) >= LIMIT:  # 잘렸을 수 있다 — 확실하지 않으면 claude에게
        raise RuntimeError(f"{typ} {len(evs)}건 — 상한에 닿음")
    return evs


def ts(s):
    return datetime.fromisoformat(s).astimezone()


def last_same(t, at, me, created):
    prev = [e for e in created if e.get("from") == "@timer" and e.get("to") == me and e.get("kind") == t["kind"]
            and e.get("ticket") != t["id"] and ts(at) - LOOKBACK <= ts(e["at"]) <= ts(at)]
    if not prev:
        raise RuntimeError(f"지난 {t['kind']} 티켓을 못 찾음({LOOKBACK.days}일 안)")
    return max(prev, key=lambda e: ts(e["at"]))


def outside(t):
    return t["to_addr"].startswith("@") and t["to_addr"] != "@await"  # @await는 엔진이 돌리는 안쪽 명령


def nothing_to_sweep(t, at, me):
    created, moves = history("ticket.created"), history("ticket.transition")
    prev = last_same(t, at, me, created)
    since = prev["at"]
    last = {e["ticket"]: e for e in created}
    last.update((e["ticket"], e) for e in moves)  # 티켓마다 마지막으로 상태가 바뀐 사건
    cache = {}

    def show(tid):
        if tid not in cache:
            cache[tid] = tf(tid, cmd="show")
        return cache[tid]

    maybe = [tid for tid, e in last.items() if tid != t["id"] and e.get("to") not in TERMINAL]
    open_ = {tid: show(tid) for tid in maybe if show(tid)["status"] not in TERMINAL}  # 지금 상태는 티켓에서 확인
    reasons = sweep_reasons(open_, last, moves, show, prev, at)
    if not reasons:
        print(f"손볼 티켓 없음 — 안 끝난 티켓 {len(open_)}개 가운데 지난 sweep({since}) 뒤 일정을 막거나 실행이 실패하거나 "
              f"전제가 바뀐 것, {STUCK.total_seconds() / 3600:g}시간 넘게 새로 멈춘 것 0건. claude 실행 없음")
        return True
    print(f"안 끝난 티켓 {len(open_)}개(상태가 바뀐 지 오래된 순):")
    for tid, x in sorted(open_.items(), key=lambda kv: ts(last[kv[0]]["at"])):
        print(f"- {tid} · {x['to_addr']} {x['kind']} · {x['status']}({last[tid]['at']}부터) · {x['title'][:60]}")
    print(f"손볼 것(since {since}):")  # 출력은 끝부분만 남을 수 있다 — 근거를 맨 뒤에
    print("\n".join(f"- {r}" for r in reasons))
    return False


def sweep_reasons(open_, last, moves, show, prev, at):
    """claude를 띄울 근거. 이미 끝난 티켓은 고칠 것이 없으니 어느 조건에서도 세지 않는다."""
    since, reasons = prev["at"], []
    s = ts(since)

    def after(typ):
        return [e for e in observe(since, typ) if ts(e["at"]) > s]

    # 1. 건너뛴 정기 일정
    skips = [e for e in after("timer.skipped") if e.get("ticket") in open_]
    rests = observe((s - LOOKBACK).isoformat(), "module.backoff") if skips else []
    reasons += [f"건너뛴 일정: /{e.get('module')} {e.get('name')} — {e['ticket']}가 막음({e['at']})" for e in skips
                if not waited_quota(e, open_[e["ticket"]], moves, rests)]

    # 2. 실패한 실행 — run.ended에는 티켓이 없어 꺼낸 기록(ticket.transition의 run)으로 잇는다
    took = {}
    for e in moves:
        if e.get("run"):
            took.setdefault(e["run"], set()).add(e["ticket"])
    for e in after("run.ended"):
        if e.get("exit_code") not in (0, TRANSIENT_EXIT):
            reasons += [f"실패한 실행: {e.get('run')}(종료 코드 {e.get('exit_code')}) — {tid}"
                        for tid in sorted(took.get(e.get("run"), set()) & open_.keys())]

    # 3. 바뀐 전제
    reasons += [f"바뀐 전제: {e['ticket']} — 참고 티켓 {e['fields']['premise_changed']}가 끝나지 못함"
                for e in after("ticket.changed") if e.get("ticket") in open_
                and isinstance(e.get("fields"), dict) and "premise_changed" in e["fields"]]

    # 4. 멈춘 티켓 — 바깥이 받았거나 바깥 답만 기다리는(블로커를 따라가면 모두 바깥인) 티켓은 뺀다
    def waits_outside(x, seen=()):
        if outside(x):
            return True
        left = [b["blocker_id"] for b in x["blockers"] if b["resolved_at"] is None]
        return bool(left) and x["id"] not in seen and all(waits_outside(show(b), (*seen, x["id"])) for b in left)

    # 지난 sweep이 이미 살펴본 것은 뺀다(issue #561). 그 sweep이 done이 아니거나 그 뒤 주가 바뀌었으면 전부 다시 본다.
    # 지난 판정은 만든 시각이 아니라 예정 시각으로 쟀으니 여기서도 예정 시각을 쓴다.
    before = show(prev["ticket"])
    seen_at = (before.get("data") or {}).get("scheduled_at")
    recheck = (before["status"] != "done" or not seen_at
               or ts(seen_at).isocalendar()[:2] != ts(at).isocalendar()[:2])

    def seen(tid, x):
        """지난 sweep 때 이미 멈춰 있었고 그 뒤 풀린 블로커도 없나(블로커가 풀려도 상태 사건은 안 남는다)."""
        return ts(seen_at) - ts(last[tid]["at"]) >= STUCK and not any(
            b["resolved_at"] is not None and b["resolved_at"] > ts(seen_at).timestamp() for b in x["blockers"])

    reasons += [f"멈춘 티켓: {tid} — {x['status']}({last[tid]['at']}부터)" for tid, x in open_.items()
                if ts(at) - ts(last[tid]["at"]) >= STUCK and not waits_outside(x) and (recheck or not seen(tid, x))]
    return reasons


def waited_quota(skip, x, moves, rests):
    """사용량 한도로 쉬는 모듈의 todo 티켓이라 건너뛰었나 — 쉼이 끝나면 엔진이 다시 꺼낸다(core._waits_quota와 같은 기준)."""
    when = ts(skip["at"])
    rest = [e for e in rests if e.get("module") == skip.get("module") and ts(e["at"]) <= when]
    if not rest or rest[-1]["type"] != "module.backoff" or rest[-1].get("failure") != "quota" or ts(rest[-1]["until"]) <= when:
        return False
    before = [e for e in moves if e["ticket"] == skip["ticket"] and ts(e["at"]) <= when]
    return (not before or before[-1]["to"] == "todo") and all(
        b["resolved_at"] is not None and b["resolved_at"] <= when.timestamp() for b in x["blockers"])


def quiet_since_last(t, at, me):
    created = observe((ts(at) - LOOKBACK).isoformat(), "ticket.created")
    since = last_same(t, at, me, created)["at"]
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
    me = os.environ.get("TF_ADDR", "/Leader")
    if t.get("kind") == "sweep":
        return 0 if nothing_to_sweep(t, at, me) else 1
    if t.get("kind") == "daily-report":
        return 0 if quiet_since_last(t, at, me) else 1
    print(f"모르는 종류 {t.get('kind')}")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
