"""정기 audit 사전 확인(agent.toml [gates] — tf issue #120·#193·#197·#223).

MODULE.md audit의 "먼저 새 근거가 있는지 본다"를 claude 없이 돌린다.
지난 감사 뒤 사건 티켓·module.* 사건·실패한 실행·no-red-test로 끝난 engine-fix가 모두 없으면 감사 기록을 남기고 종료 코드 0 → 엔진이 claude 없이 done.
소음은 근거로 세지 않는다(issue #340): module.backoff·backoff_ended 사건과 종료 코드 75(일시 실패 — 엔진이 쉬었다 다시 시도) 실행,
정기 일정이 낳은 @up 보고(trace 뿌리가 @timer 티켓, issue #512).
그 밖(근거 있음, @timer가 아님, 무엇이든 확실하지 않음)은 0이 아닌 코드 → claude가 평소대로 감사한다.
"""
import glob, json, os, re, subprocess, sys
from datetime import datetime

LIMIT = 100000
STAMP = '감사 시각(다음 감사의 "지난 감사 시각"): '
NOISE_TYPES = ("module.backoff", "module.backoff_ended")
TRANSIENT_EXIT = 75  # 엔진 runner.TEMPFAIL
NO_RED_TEST = re.compile(r"^[\s>*`-]*no-red-test:\s*\S", re.M)  # 팩 DV engine-fix 3.5)의 탈출구 줄


def observe(since, typ):
    out = subprocess.run(["tf", "observe", "--since", since, "--type", typ, "--limit", str(LIMIT)],
                         capture_output=True, text=True, timeout=120, check=True).stdout
    evs = json.loads(out)
    if len(evs) >= LIMIT:  # 잘렸을 수 있다 — 확실하지 않으면 claude에게
        raise RuntimeError(f"{typ} {len(evs)}건 — 상한에 닿음")
    # --since는 그 시각을 포함한다 — 지난 감사가 이미 본 경계 사건은 뺀다(issue #251)
    s = datetime.fromisoformat(since).astimezone()
    return [e for e in evs if datetime.fromisoformat(e["at"]).astimezone() > s]


def last_audit_time():
    best = None
    for p in glob.glob("notes/audits/*-periodic.md"):
        with open(p, encoding="utf-8") as f:
            m = re.search("^" + re.escape(STAMP) + r"(\S+)", f.read(), re.M)
        if m:
            t = datetime.fromisoformat(m.group(1))
            if best is None or t > best[0]:
                best = (t, m.group(1))
    if best is None:  # 첫 감사는 7일 전부터 넓게 본다 — claude 몫
        raise RuntimeError("지난 감사 시각을 못 찾음")
    return best[1]


def tf_json(*args):
    return json.loads(subprocess.run(["tf", *args], capture_output=True, text=True, timeout=120, check=True).stdout)


def timer_report(e):
    """정기 일정이 낳은 @up 보고(trace 뿌리가 @timer 티켓인 report)는 새 근거가 아니다(tf issue #512).

    trace는 "<층>:<뿌리 티켓 ID>"다. 조치할 일이 있으면 Leader가 improve·decision을 따로 보내므로 그쪽이 근거로 잡힌다."""
    if e.get("to") != "@up" or e.get("kind") != "report":
        return False
    root = str(e.get("trace") or "").rpartition(":")[2]
    try:
        return bool(root) and tf_json("show", root).get("from_addr") == "@timer"
    except subprocess.CalledProcessError:  # 뿌리를 못 찾음(바깥 층 trace 등) — 근거로 센다
        return False


def no_red_test(since):
    """구간 안에 engine-fix를 받는 모듈이 done 하며 결과에 `no-red-test: <이유>` 줄을 쓴 티켓(tf issue #494).

    팩 DV 머지 관문(#492)의 탈출구는 DV가 스스로 쓴다 — 그 결과 `## 확인`에 남긴 같은 줄을 티켓 기록에서 센다."""
    done = [e for e in observe(since, "ticket.transition") if e.get("to") == "done"]
    if not done:
        return []
    fixers = {m.get("address") for m in tf_json("dir") if "engine-fix" in (m.get("accepts") or {})}
    hits = []
    for e in done:
        if e.get("by") in fixers:
            t = tf_json("show", e["ticket"])
            if t.get("kind") == "engine-fix" and NO_RED_TEST.search(t.get("result") or ""):
                hits.append(t.get("id", e["ticket"]))
    return hits


def main():
    t = json.load(sys.stdin)
    if t.get("from_addr") != "@timer":
        print(f"from_addr {t.get('from_addr')} — @timer가 아님")
        return 1
    at = (t.get("data") or {}).get("scheduled_at")
    if not at:
        print("data.scheduled_at 없음")
        return 1
    since = last_audit_time()
    # 밀린 타이머 티켓 — 뒤에 돈 감사가 이 구간을 이미 덮었다. 기록을 남기면 "지난 감사 시각"이 뒤로 가므로 남기지 않는다(issue #253)
    if datetime.fromisoformat(since).astimezone() >= datetime.fromisoformat(at).astimezone():
        print(f"이미 감사한 구간 — 지난 감사 시각 {since} ≥ 이 일정 {at}. claude 실행 없음")
        return 0
    me = os.environ.get("TF_ADDR", "/AU")
    tickets = [e for e in observe(since, "ticket.created")
               if e.get("from") not in ("@timer", me) and not timer_report(e)]
    modules = [e for e in observe(since, "module.") if e.get("type") not in NOISE_TYPES]
    failed = [e for e in observe(since, "run.ended") if e.get("exit_code") not in (0, TRANSIENT_EXIT)]
    red = no_red_test(since)
    if tickets or modules or failed or red:
        print(f"새 근거 있음(since {since}): 티켓 {[e.get('ticket') for e in tickets]} · "
              f"module.* {[e.get('type') for e in modules]} · 실패 실행 {[(e.get('run'), e.get('exit_code')) for e in failed]}\n"
              f"no-red-test 점검(since {since}): {len(red)}건 {red}")
        return 1
    os.makedirs("notes/audits", exist_ok=True)
    path = f"notes/audits/{at[:10]}-{t['id']}-periodic.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# 정기 감사 {t['id']} — 사전 확인 스크립트\n\n"
                f"{STAMP}{at}\n"
                f"새 근거 없음 — {since} 뒤 사건 티켓·module.* 사건(backoff 빼고)·실패한 실행(종료 코드 75 빼고)이 모두 없다. claude 실행 없음.\n")
    print(f"새 근거 없음({since} 뒤 사건 티켓·module.*·실패 실행 0건) — {path}에 기록")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
