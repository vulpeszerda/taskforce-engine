#!/usr/bin/env python3
"""biz-wiz 티켓 CLI — 모듈 사이의 모든 일은 이 도구로만 만들고 바꾼다.

계약: CONTRACTS.md § Ticket, 운영 모델: WORKFLOW.md § 2·§ 3.
신원은 항상 --as <에이전트 이름>으로 밝힌다(예: m4-leader, m4-score, orch-leader, human).
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(os.environ.get("TASKFORCE_ROOT", Path(__file__).resolve().parent.parent))
TICKETS = ROOT / "tickets"
RUNS = ROOT / "runs"
STATE = ROOT / "harness" / "state.json"

MODULES = ["ORCH", "M1", "M2", "M3", "M4", "M5", "ST", "M6", "AU", "사람"]
PIPELINE_ORDER = {m: i for i, m in enumerate(MODULES)}
TYPES = ["handoff", "request", "recall", "reply", "task", "improve", "approval"]
BACKLOG_TYPES = {"task", "improve"}
NEEDS_REPLY = {"request", "recall", "approval"}
STATUSES = ["todo", "doing", "blocked", "done", "dropped"]
PRIORITIES = ["P0", "P1", "P2", "P3"]
DEFAULT_PRIORITY = {"handoff": "P2", "request": "P1", "recall": "P1", "reply": "P1",
                    "approval": "P1", "task": "P3", "improve": "P3"}
AGING_EVERY = 5       # todo로 N tick 대기할 때마다 한 단계 상승(최대 P1)
BRAKE_AFTER = 10      # request·recall이 N tick 넘게 todo면 dropped + 실패 reply
MAX_ATTEMPTS = 2      # 같은 대상에 대한 request 최대 횟수

FIELDS = ["id", "type", "assignee", "queue", "reporter", "priority", "priority_note", "status",
          "title", "target", "ask", "tags", "parent", "blocked_by", "worker", "attempts",
          "created_tick", "updated_tick", "aged_tick", "run", "report", "result"]
LIST_FIELDS = {"target", "tags", "blocked_by"}


class TicketError(Exception):
    pass


# ---------- 신원 ----------
def identity(name):
    """에이전트 이름 → (모듈, 역할, 리더 여부)."""
    if name == "human":
        return "사람", "human", True
    m = re.fullmatch(r"(orch|m[1-6]|st|au)-([a-z0-9-]+)", name)
    if not m:
        raise TicketError(f"알 수 없는 신원 '{name}' — '<모듈>-<역할>' 형식(m4-leader, m4-score …) 또는 human")
    mod = m.group(1).upper()
    return mod, m.group(2), m.group(2) == "leader"


# ---------- 상태(전역 tick·run) ----------
def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"tick": 0, "run": None, "next_id": 1}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------- 파일 입출력 ----------
def parse(path):
    text = path.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not m:
        raise TicketError(f"{path.name}: 프론트매터 없음")
    data = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in LIST_FIELDS:
            v = [x.strip() for x in v.strip("[]").split(",") if x.strip()]
        elif k in ("attempts", "created_tick", "updated_tick", "aged_tick"):
            v = int(v) if v else 0
        data[k] = v
    data["_body"] = m.group(2)
    return data


def dump(t):
    lines = ["---"]
    for k in FIELDS:
        v = t.get(k, [] if k in LIST_FIELDS else "")
        if k in LIST_FIELDS:
            v = "[" + ", ".join(v) + "]"
        v = str(v).replace("\n", " ")
        lines.append(f"{k}: {v}".rstrip())
    lines.append("---")
    body = t.get("_body", "").strip("\n")
    return "\n".join(lines) + "\n" + (body + "\n" if body else "")


def path_of(tid):
    return TICKETS / f"{tid}.md"


def load(tid):
    p = path_of(tid)
    if not p.exists():
        raise TicketError(f"{tid} 없음")
    return parse(p)


def save(t):
    TICKETS.mkdir(parents=True, exist_ok=True)
    path_of(t["id"]).write_text(dump(t), encoding="utf-8")


def all_tickets():
    if not TICKETS.exists():
        return []
    return [parse(p) for p in sorted(TICKETS.glob("T-*.md"))]


# ---------- 전이 로그 ----------
def log(st, actor, tid, msg):
    if not st.get("run"):
        return
    RUNS.mkdir(parents=True, exist_ok=True)
    p = RUNS / f"{st['run']}.md"
    if not p.exists():
        p.write_text(f"---\nid: {st['run']}\n---\n## 전이 로그\n", encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write(f"- t{st['tick']} [{actor}] {tid} {msg}\n")


# ---------- 정렬(꺼내는 순서) ----------
def pick_key(t):
    return (PRIORITIES.index(t["priority"]), 0 if t["queue"] == "inbox" else 1, t["created_tick"], t["id"])


def bump(p):
    i = PRIORITIES.index(p)
    return PRIORITIES[max(1, i - 1)] if i > 1 else p


# ---------- 명령 ----------
def cmd_new(a, st):
    mod, role, leader = identity(a.as_)
    if not leader:
        raise TicketError("워커는 티켓을 만들 수 없다 — 리더에게 report 하라")
    if a.type not in TYPES:
        raise TicketError(f"type은 {TYPES} 중 하나")
    to = a.to
    if to not in MODULES:
        raise TicketError(f"--to는 {MODULES} 중 하나")
    if a.type in BACKLOG_TYPES and to != mod:
        raise TicketError("task·improve는 자기 모듈 backlog에만 넣을 수 있다")
    if a.type == "recall":
        if to != "ST":
            raise TicketError("recall은 ST에만 보낸다")
        if not a.tags:
            raise TicketError("recall에는 --tags가 필요하다")
    if a.type == "approval" and to != "사람":
        raise TicketError("approval은 사람(--to 사람)에게만 보낸다")
    if a.type == "reply" and not a.parent:
        raise TicketError("reply에는 --parent(원 티켓)가 필요하다")
    priority = a.priority or DEFAULT_PRIORITY[a.type]
    if priority not in PRIORITIES:
        raise TicketError(f"priority는 {PRIORITIES} 중 하나")
    if a.priority and a.priority != DEFAULT_PRIORITY[a.type] and not a.priority_note:
        raise TicketError("기본값과 다른 priority에는 --priority-note(근거)가 필요하다")
    target = [x for x in (a.target or "").split(",") if x]
    attempts = 0
    if a.type == "request" and target:
        attempts = 1 + sum(1 for t in all_tickets()
                           if t["type"] == "request" and t["reporter"] == mod and t["assignee"] == to
                           and set(t.get("target", [])) & set(target))
        if attempts > MAX_ATTEMPTS:
            raise TicketError(f"같은 대상 request는 {MAX_ATTEMPTS}회까지 — 대상을 보류하라")
    tid = f"T-{st['next_id']:04d}"
    st["next_id"] += 1
    t = {"id": tid, "type": a.type, "assignee": to,
         "queue": "backlog" if a.type in BACKLOG_TYPES else "inbox",
         "reporter": mod, "priority": priority, "priority_note": a.priority_note or "",
         "status": "todo", "title": a.title, "target": target, "ask": a.ask or "",
         "tags": [x for x in (a.tags or "").split(",") if x], "parent": a.parent or "",
         "blocked_by": [], "worker": "", "attempts": attempts,
         "created_tick": st["tick"], "updated_tick": st["tick"], "aged_tick": st["tick"],
         "run": st.get("run") or "", "report": "", "result": "", "_body": ""}
    save(t)
    log(st, a.as_, tid, f"생성 {a.type} {mod}→{to} {priority} \"{a.title}\"")
    print(tid)


def own_leader(a, t):
    mod, _, leader = identity(a.as_)
    if not (leader and mod == t["assignee"]):
        raise TicketError(f"{t['id']}는 {t['assignee']} 리더만 바꿀 수 있다")
    return mod


def transition(a, st, t, to, extra=""):
    frm = t["status"]
    t["status"] = to
    t["updated_tick"] = st["tick"]
    save(t)
    log(st, a.as_, t["id"], f"{frm}→{to}{(' ' + extra) if extra else ''}")


def cmd_take(a, st):
    t = load(a.id)
    own_leader(a, t)
    if t["status"] != "todo":
        raise TicketError(f"todo만 꺼낼 수 있다(현재 {t['status']})")
    t["worker"] = a.worker or "leader"
    transition(a, st, t, "doing", f"worker={t['worker']}")


def cmd_block(a, st):
    t = load(a.id)
    own_leader(a, t)
    if t["status"] != "doing":
        raise TicketError("doing만 blocked로 둘 수 있다")
    deps = [x for x in a.by.split(",") if x]
    for d in deps:
        load(d)
    t["blocked_by"] = deps
    transition(a, st, t, "blocked", f"blocked_by={','.join(deps)}")


def cmd_resume(a, st):
    t = load(a.id)
    own_leader(a, t)
    if t["status"] != "blocked":
        raise TicketError("blocked만 재개할 수 있다")
    t["blocked_by"] = []
    transition(a, st, t, "doing", "재개")


def cmd_report(a, st):
    mod, role, leader = identity(a.as_)
    t = load(a.id)
    if mod != t["assignee"]:
        raise TicketError("자기 모듈 티켓에만 보고할 수 있다")
    if not leader and t["worker"] != role:
        raise TicketError(f"{t['id']}는 {t['worker'] or '미배정'} 워커 담당이다")
    if t["status"] != "doing":
        raise TicketError("doing 상태 티켓에만 보고한다")
    t["report"] = a.text
    t["updated_tick"] = st["tick"]
    t["_body"] = (t.get("_body", "") + f"\n## 보고 t{st['tick']} ({a.as_})\n{a.text}\n").lstrip("\n")
    save(t)
    log(st, a.as_, t["id"], "보고")


def make_reply(st, actor, t, result, failed=False):
    rid = f"T-{st['next_id']:04d}"
    st["next_id"] += 1
    r = {"id": rid, "type": "reply", "assignee": t["reporter"], "queue": "inbox",
         "reporter": t["assignee"], "priority": "P1", "priority_note": "",
         "status": "todo", "title": ("[실패] " if failed else "") + f"회신: {t['title']}",
         "target": t.get("target", []), "ask": "", "tags": t.get("tags", []), "parent": t["id"],
         "blocked_by": [], "worker": "", "attempts": 0,
         "created_tick": st["tick"], "updated_tick": st["tick"], "aged_tick": st["tick"],
         "run": st.get("run") or "", "report": "", "result": result, "_body": ""}
    save(r)
    log(st, actor, rid, f"생성 reply {t['assignee']}→{t['reporter']} P1 (parent {t['id']})")
    return rid


def cmd_done(a, st):
    t = load(a.id)
    own_leader(a, t)
    if t["status"] != "doing":
        raise TicketError("doing만 done으로 바꿀 수 있다")
    t["result"] = a.result
    transition(a, st, t, "done")
    if t["type"] in NEEDS_REPLY and t["reporter"] != t["assignee"]:
        print(make_reply(st, a.as_, t, a.result))


def cmd_drop(a, st):
    t = load(a.id)
    mod, _, leader = identity(a.as_)
    if not ((leader and mod == t["assignee"]) or (leader and mod == "ORCH")):
        raise TicketError("assignee 리더나 ORCH 리더만 dropped로 바꿀 수 있다")
    if t["status"] in ("done", "dropped"):
        raise TicketError("이미 끝난 티켓")
    t["result"] = f"dropped: {a.reason}"
    transition(a, st, t, "dropped", a.reason)
    if t["type"] in NEEDS_REPLY and t["reporter"] != t["assignee"]:
        print(make_reply(st, a.as_, t, f"실패: {a.reason}", failed=True))


def cmd_queue(a, st):
    mod = a.module
    rows = [t for t in all_tickets() if t["assignee"] == mod
            and (a.all or t["status"] in ("todo", "doing", "blocked"))]
    rows.sort(key=lambda t: (STATUSES.index(t["status"]) if t["status"] != "todo" else -1, *pick_key(t)))
    if a.json:
        print(json.dumps([{k: v for k, v in t.items() if k != "_body"} for t in rows], ensure_ascii=False))
        return
    if not rows:
        print(f"{mod}: 큐 비어 있음")
        return
    print(f"{mod} 큐 (꺼내는 순서)")
    for t in rows:
        wait = st["tick"] - t["created_tick"]
        print(f"  {t['id']}  {t['status']:<7} {t['priority']} {t['queue']:<7} {t['type']:<8} "
              f"from {t['reporter']:<4} 대기 {wait:>2}t  {t['title']}")


def top_todo(mod):
    rows = [t for t in all_tickets() if t["assignee"] == mod and t["status"] == "todo"]
    return min(rows, key=pick_key) if rows else None


def cmd_next(a, st):
    t = top_todo(a.module)
    print(t["id"] if t else "")


def cmd_show(a, st):
    print(path_of(a.id).read_text(encoding="utf-8"), end="")


def cmd_board(a, st):
    ts = all_tickets()
    print(f"run={st.get('run')} tick={st['tick']}")
    print(f"{'모듈':<5} {'todo':>4} {'doing':>5} {'blocked':>7} {'inbox':>5} {'backlog':>7}  맨 위")
    for m in MODULES:
        mine = [t for t in ts if t["assignee"] == m]
        live = [t for t in mine if t["status"] in ("todo", "doing", "blocked")]
        top = top_todo(m)
        print(f"{m:<5} {sum(t['status']=='todo' for t in mine):>4} {sum(t['status']=='doing' for t in mine):>5} "
              f"{sum(t['status']=='blocked' for t in mine):>7} {sum(t['queue']=='inbox' for t in live):>5} "
              f"{sum(t['queue']=='backlog' for t in live):>7}  "
              f"{(top['id'] + ' ' + top['priority']) if top else '-'}")


def cmd_wake(a, st):
    """ORCH 디스패치: 맨 위 티켓이 가장 급한 모듈."""
    cands = [(pick_key(t)[:3], PIPELINE_ORDER[m], m) for m in MODULES if m != "사람"
             for t in [top_todo(m)] if t]
    print(min(cands)[2] if cands else "")


def cmd_run_start(a, st):
    mod, _, leader = identity(a.as_)
    if not (mod == "ORCH" and leader):
        raise TicketError("run-start는 ORCH 리더만")
    st["run"] = a.id
    save_state(st)
    log(st, a.as_, "-", "run 시작")
    print(a.id)


def cmd_tick(a, st):
    mod, _, leader = identity(a.as_)
    if not (mod == "ORCH" and leader):
        raise TicketError("tick은 ORCH 리더만")
    st["tick"] += 1
    for t in all_tickets():
        if t["status"] != "todo":
            continue
        if t["type"] in ("request", "recall") and st["tick"] - t["created_tick"] > BRAKE_AFTER:
            t["result"] = f"dropped: {BRAKE_AFTER} tick 초과 대기(브레이크)"
            transition(a, st, t, "dropped", "브레이크")
            make_reply(st, a.as_, t, "실패: 대기 초과(브레이크)", failed=True)
            continue
        if st["tick"] - t["aged_tick"] >= AGING_EVERY and PRIORITIES.index(t["priority"]) > 1:
            old = t["priority"]
            t["priority"] = bump(old)
            t["priority_note"] = "에이징"
            t["aged_tick"] = st["tick"]
            save(t)
            log(st, a.as_, t["id"], f"에이징 {old}→{t['priority']}")
    print(st["tick"])


def main(argv=None):
    p = argparse.ArgumentParser(prog="ticket.py", description="biz-wiz 티켓 CLI")
    p.add_argument("--as", dest="as_", required=False, help="에이전트 이름(m4-leader, m4-score, orch-leader, human)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("new", help="티켓 생성(리더만)")
    s.add_argument("--type", required=True)
    s.add_argument("--to", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--ask")
    s.add_argument("--target")
    s.add_argument("--tags")
    s.add_argument("--priority")
    s.add_argument("--priority-note", dest="priority_note")
    s.add_argument("--parent")
    s.set_defaults(fn=cmd_new)

    for name, fn, extra in [("take", cmd_take, "worker"), ("block", cmd_block, "by"),
                            ("resume", cmd_resume, None), ("report", cmd_report, "text"),
                            ("done", cmd_done, "result"), ("drop", cmd_drop, "reason")]:
        s = sub.add_parser(name)
        s.add_argument("id")
        if extra:
            s.add_argument(f"--{extra}", required=extra != "worker")
        s.set_defaults(fn=fn)

    s = sub.add_parser("queue", help="모듈 큐 보기")
    s.add_argument("module")
    s.add_argument("--all", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_queue)
    s = sub.add_parser("next", help="모듈의 다음 꺼낼 티켓 ID")
    s.add_argument("module")
    s.set_defaults(fn=cmd_next)
    s = sub.add_parser("show")
    s.add_argument("id")
    s.set_defaults(fn=cmd_show)
    sub.add_parser("board", help="전 모듈 큐 현황").set_defaults(fn=cmd_board)
    sub.add_parser("wake", help="다음에 깨울 모듈(ORCH 디스패치)").set_defaults(fn=cmd_wake)
    s = sub.add_parser("run-start")
    s.add_argument("id")
    s.set_defaults(fn=cmd_run_start)
    sub.add_parser("tick", help="tick 진행 + 에이징·브레이크(ORCH만)").set_defaults(fn=cmd_tick)

    # --as 는 어느 위치에 와도 받는다(ticket.py new --as m4-leader … 처럼)
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--as" in argv:
        i = argv.index("--as")
        argv = ["--as", argv[i + 1]] + argv[:i] + argv[i + 2:]
    a = p.parse_args(argv)
    needs_identity = a.cmd not in ("queue", "next", "show", "board", "wake")
    if needs_identity and not a.as_:
        p.error("--as <에이전트 이름>이 필요하다")
    if a.cmd in ("queue", "next") and a.module not in MODULES:
        p.error(f"모듈은 {MODULES} 중 하나")
    st = load_state()
    try:
        a.fn(a, st)
    except TicketError as e:
        print(f"거부: {e}", file=sys.stderr)
        return 2
    save_state(st)
    return 0


if __name__ == "__main__":
    sys.exit(main())
