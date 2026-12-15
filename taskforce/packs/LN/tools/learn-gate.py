"""LN 정기 learn 사전 확인(agent.toml [gates] — tf issue #310).

LN은 관찰 기록을 못 보고, learn은 장부(notes/signals.md·notes/on-hold.md)만으로 판단한다(MODULE.md).
그래서 장부가 지난 learn 뒤 그대로면 새로 볼 것이 없다 → 종료 코드 0 → 엔진이 claude 없이 done.
장부가 그대로여도 효과 장부(notes/effects.md)에 다시 볼 날이 지난 '재는 중' 항목이 있으면 claude에게 넘긴다(issue #344).
claude에게 넘길 때마다 그때의 장부 해시와 티켓을 notes/learn-gate.json에 적는다.
같은 티켓이 다시 오면(실패 뒤 재시도) 다시 claude에게 넘긴다. 그 밖(@timer가 아님, 확실하지 않음)도 0이 아닌 코드.

`--resync <티켓ID>`: learn이 장부를 고쳤으면 끝에 돌린다 — 지금 장부 해시로 상태 파일을 다시 써서
다음 learn이 자기 수정 때문에 헛돌지 않게 한다(issue #526). LN은 동시에 하나만 돌므로(concurrency 1)
learn 도중 다른 실행이 signals.md에 쓴 신호를 덮을 일은 없다.
"""
import datetime, hashlib, json, os, re, sys

EFFECTS = "notes/effects.md"
LEDGER = ("notes/signals.md", "notes/on-hold.md", EFFECTS)
STATE = "notes/learn-gate.json"
DUE = re.compile(r"다시 볼 날: (\d{4}-\d{2}-\d{2}).*상태: 재는 중")


def overdue(today):
    if not os.path.exists(EFFECTS):
        return []
    with open(EFFECTS, encoding="utf-8") as f:
        return [m.group(1) for m in map(DUE.search, f) if m and m.group(1) <= today]


def ledger_hash():
    h = hashlib.sha256()
    for p in LEDGER:
        h.update(p.encode() + b"\0")
        if os.path.exists(p):
            with open(p, "rb") as f:
                h.update(f.read())
        h.update(b"\0")
    return h.hexdigest()


def write_state(h, ticket):
    os.makedirs("notes", exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"hash": h, "ticket": ticket}, f)


def main():
    if sys.argv[1:2] == ["--resync"]:
        write_state(ledger_hash(), sys.argv[2])
        print(f"상태 파일을 지금 장부 해시로 맞춤({sys.argv[2]})")
        return 0
    t = json.load(sys.stdin)
    if t.get("from_addr") != "@timer":
        print(f"from_addr {t.get('from_addr')} — @timer가 아님")
        return 1
    h, st = ledger_hash(), {}
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            st = json.load(f)
    due = overdue(((t.get("data") or {}).get("scheduled_at") or datetime.date.today().isoformat())[:10])
    if st.get("hash") == h and st.get("ticket") != t.get("id") and not due:
        print(f"장부가 지난 learn({st.get('ticket')}) 뒤 그대로 — 새 신호 없음. claude 실행 없음")
        return 0
    write_state(h, t.get("id"))
    print(f"다시 볼 날이 지난 효과 항목 {len(due)}개 — claude가 잰다" if due else "장부가 바뀜(또는 첫 learn·재시도) — claude가 돌아본다")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
