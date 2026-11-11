"""Leader 성장 점검(agent.toml [gates] growth-check — tf issue #355, timer-gate.py와 같은 방식).

AR(설계)은 observe를 못 본다. Leader가 대신 층의 흐름을 집계해, 지난 점검 때 없던 신호가 생겼을 때만
/AR에 growth-check 티켓을 보낸다. 보냈거나 새 신호가 없으면 종료 코드 0 → 엔진이 claude 없이 done.
신호 키(기준은 아래 상수):
- share:/M — 한 모듈의 실행 시간(run_min) 합이 층 전체의 SHARE 이상
- wait:/M:kind — 대기 p90 ≥ WAIT_P90_MIN분(표본 WAIT_N개 이상) 또는 열린 티켓 OPEN_MAX개 이상
- conc:/M:a→b — tf dir의 concurrency가 지난 점검 기록과 다름
- kinds:/M:n — 받는 종류(improve 빼고)가 KINDS_MAX개 이상
- human:/M:kind — 사람(@outer)이 시작한 서로 다른 trace HUMAN_TRACES개 이상에서 나옴(directive·decision 빼고)
지난 키·concurrency 표는 notes/growth/last.json(보내는 데 성공한 뒤에만 쓴다).
그 밖(@timer가 아님, 상한에 닿음, 무엇이든 확실하지 않음)은 0이 아닌 코드 → claude가 직접 본다.
"""
import json, os, subprocess, sys
from datetime import datetime, timedelta

LIMIT = 10000
LOOKBACK = timedelta(days=8)  # 지난 growth-check 티켓을 찾는 범위
FIRST = timedelta(days=7)  # 처음이면 7일 전부터
SHARE = 0.5
WAIT_P90_MIN, WAIT_N, OPEN_MAX = 120, 3, 5
KINDS_MAX = 5
HUMAN_TRACES = 3
SAMPLES = 3  # 신호마다 refs로 붙이는 표본 티켓 수
STATE = "notes/growth/last.json"


def tf(*args):
    return json.loads(subprocess.run(["tf", *args], capture_output=True, text=True, timeout=120, check=True).stdout)


def ts(s):
    return datetime.fromisoformat(s).astimezone()


def signals(win, created, stats, dirs, last):
    """→ [{key, what, value, samples}]"""
    out = []
    mods = {}
    for g in stats.get("groups") or []:
        if not str(g.get("to", "")).startswith("/"):
            continue
        m = mods.setdefault(g["to"], {"to": g["to"], "run_min": 0.0, "received": 0, "open": 0, "wait_p90": None})
        m["run_min"] = round(m["run_min"] + (g.get("run_min") or 0), 1)
        m["received"] += g.get("received") or 0
        m["open"] += g.get("open") or 0
        p90 = (g.get("wait_min") or {}).get("p90")
        if p90 is not None and (m["wait_p90"] is None or p90 > m["wait_p90"]):
            m["wait_p90"] = p90
        w = g.get("wait_min") or {}
        if g.get("kind") and ((w.get("p90") or 0) >= WAIT_P90_MIN and (w.get("n") or 0) >= WAIT_N
                              or (g.get("open") or 0) >= OPEN_MAX):
            out.append({"key": f"wait:{g['to']}:{g['kind']}", "what": f"{g['to']}의 {g['kind']}가 밀림",
                        "value": f"대기 p90 {w.get('p90')}분(n={w.get('n')}) · 열린 티켓 {g.get('open')}",
                        "samples": [e["ticket"] for e in win if e.get("to") == g["to"] and e.get("kind") == g["kind"]]})
    total = sum(m["run_min"] for m in mods.values())
    for m in mods.values():
        m["share"] = round(m["run_min"] / total, 2) if total else 0
        if total and m["share"] >= SHARE:
            out.append({"key": f"share:{m['to']}", "what": f"{m['to']}에 실행 시간이 쏠림",
                        "value": f"{m['share']:.0%}({m['run_min']}분 / 층 {round(total, 1)}분)",
                        "samples": [e["ticket"] for e in win if e.get("to") == m["to"]]})
    conc = {}
    for d in dirs:
        a = d["address"]
        conc[a] = d.get("concurrency", 1)
        kinds = [k for k in d.get("accepts") or {} if k != "improve"]
        m = mods.setdefault(a, {"to": a, "run_min": 0.0, "received": 0, "open": 0, "wait_p90": None, "share": 0})
        m.update(concurrency=conc[a], kinds=len(kinds))
        old = (last.get("concurrency") or {}).get(a)
        if old is not None and old != conc[a]:
            out.append({"key": f"conc:{a}:{old}→{conc[a]}", "what": f"{a}의 동시 실행 수가 바뀜",
                        "value": f"{old} → {conc[a]}", "samples": []})
        if len(kinds) >= KINDS_MAX:
            out.append({"key": f"kinds:{a}:{len(kinds)}", "what": f"{a}가 받는 종류가 많음",
                        "value": ", ".join(kinds), "samples": []})
    roots = {e["ticket"] for e in created if e.get("from") == "@outer" and str(e.get("trace", "")).endswith(":" + e["ticket"])}
    human = {}
    for e in win:
        root = str(e.get("trace", "")).rsplit(":", 1)[-1]
        if root in roots and str(e.get("to", "")).startswith("/") and e.get("kind") not in ("directive", "decision"):
            human.setdefault((e["to"], e["kind"]), {}).setdefault(e["trace"], e["ticket"])
    for (to, kind), traces in human.items():
        if len(traces) >= HUMAN_TRACES:
            out.append({"key": f"human:{to}:{kind}", "what": f"사람이 시킨 일이 {to} {kind}로 되풀이됨",
                        "value": f"사람이 시작한 trace {len(traces)}개", "samples": list(traces.values())})
    return out, sorted(mods.values(), key=lambda m: -m["run_min"]), conc


def main():
    t = json.load(sys.stdin)
    if t.get("from_addr") != "@timer":
        print(f"from_addr {t.get('from_addr')} — @timer가 아님")
        return 1
    at = (t.get("data") or {}).get("scheduled_at")
    if not at:
        print("data.scheduled_at 없음")
        return 1
    me = os.environ.get("TF_ADDR", "/Leader")
    created = tf("observe", "--since", (ts(at) - LOOKBACK).isoformat(), "--type", "ticket.created", "--limit", str(LIMIT))
    if len(created) >= LIMIT:  # 잘렸을 수 있다 — 확실하지 않으면 claude에게
        raise RuntimeError(f"ticket.created {len(created)}건 — 상한에 닿음")
    prev = [e for e in created if e.get("from") == "@timer" and e.get("to") == me and e.get("kind") == t["kind"]
            and e.get("ticket") != t["id"] and ts(e["at"]) <= ts(at)]
    since = max(prev, key=lambda e: ts(e["at"]))["at"] if prev else (ts(at) - FIRST).isoformat()
    win = [e for e in created if ts(since) < ts(e["at"]) <= ts(at)]
    stats = tf("observe", "--stats", "--since", since, "--until", at)
    try:
        with open(STATE, encoding="utf-8") as f:
            last = json.load(f)
    except FileNotFoundError:
        last = {}
    dirs = tf("dir")
    # 한 주 동안 실행·티켓·모듈이 하나도 없을 리 없다 — 비었으면 입력을 못 읽은 것이니 "새 신호 없음"으로 넘기지 않는다
    groups = (stats or {}).get("groups") or []
    if not groups or not sum(g.get("run_min") or 0 for g in groups):
        print(f"tf observe --stats 결과에 실행 시간이 없음({since} ~ {at}) — 입력을 못 읽었을 수 있다")
        return 1
    if not created:
        print(f"tf observe --type ticket.created 결과가 비었음({at} 앞 {LOOKBACK}) — 입력을 못 읽었을 수 있다")
        return 1
    if not dirs:
        print("tf dir 결과가 비었음 — 입력을 못 읽었을 수 있다")
        return 1
    sigs, mods, conc = signals(win, created, stats, dirs, last)
    old = set(last.get("keys") or [])
    new = [s for s in sigs if s["key"] not in old]
    if not new:
        print(f"새 신호 없음({since} ~ {at}) — 지금 신호 {[s['key'] for s in sigs]}는 지난 점검에도 있었다. AR에 안 보냄")
        return 0
    refs = []
    for s in new:
        s["new"] = True
        refs += [r for r in s["samples"][-SAMPLES:] if r not in refs]
    title = f"성장 점검 {at[:10]} — 새 신호 {len(new)}개({', '.join(s['key'] for s in new[:3])})"
    if len(title) > 80:
        title = title[:79] + "…"
    rows = "\n".join(f"| {'새' if s.get('new') else ''} | `{s['key']}` | {s['what']} | {s['value']} |" for s in sigs)
    body = (f"Leader의 성장 점검 스크립트가 {since} ~ {at}의 층 흐름을 집계했다. 지난 점검 때 없던 신호가 생겨 보낸다.\n"
            f"모듈을 새로 만들지·나눌지·그대로 둘지 판단해 달라 — 제안할 것이 없으면 그 판단과 이유만 남겨도 된다.\n\n"
            f"## 신호\n| | 키 | 무엇 | 값 |\n|---|---|---|---|\n{rows}\n\n"
            f"표본 티켓은 refs에 있다(신호마다 최대 {SAMPLES}개). 모듈별 수치는 data.modules.\n")
    data = {"window": {"since": since, "until": at},
            "signals": [{k: v for k, v in s.items() if k != "samples"} for s in sigs], "modules": mods}
    args = ["send", "/AR", "growth-check", "--title", title, "--body", body, "--data", json.dumps(data, ensure_ascii=False)]
    if refs:
        args += ["--refs", ",".join(refs)]
    r = tf(*args)
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"checked_at": at, "keys": [s["key"] for s in sigs], "concurrency": conc}, f, ensure_ascii=False, indent=1)
    print(f"새 신호 {[s['key'] for s in new]} — /AR에 growth-check 보냄: {r.get('id') if isinstance(r, dict) else r}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as ex:  # 무엇이든 실패하면 claude가 평소대로
        print(f"사전 확인 실패: {ex!r}")
        sys.exit(2)
