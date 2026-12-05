"""티켓 대시보드(issue #39) — 진행 상태를 보고 그 자리에서 처리하는 사람용 창구.

`taskforce dashboard <project> [--port 8787]`로 사람이 필요할 때 띄운다(하트비트가 돌리지 않는다 — 엔진 #20과 같은 경계).
기본은 127.0.0.1에만 연다. 바깥에서 쓰려면 앞에 대시보드 허브(hub.py, issue #49)를 둔다 — 로그인은 허브가 맡는다.
화면은 정적 HTML/JS 한 장이고, 아래 JSON API를 부른다. 바뀐 것은 실시간 구독(/api/events, issue #45)으로 바로 알고,
짧은 주기 새로 고침은 연결이 끊겼을 때의 대비다. 폭 640px 이하(휴대폰)에서는 카드 목록·전체 화면 상세로 바뀐다.
inbox 카드는 첫 줄 요약으로 접어 두고, 펼치면 본문을 마크다운(md — 제목·목록·표·코드)으로 그린다(issue #74).

    GET  /api/board            모듈별 티켓(todo·doing·막힘·끝남), 사람 inbox, 내가 보낸 지시
    GET  /api/summary          층 이름·사람 대기 수·처리 중 수(허브의 인스턴스 카드용)
    GET  /api/ticket/<id>      티켓 상세(title·body·data·blockers·refs·thread·log, md = body를 그린 HTML)
    GET  /api/attachment/sha256:<해시>  첨부 보기 — HTML은 sandbox로 열고, 나머지는 내려받기(issue #102)
    GET  /api/events?since=N  seq N 다음 사건(없으면 최대 25초 기다림, since가 없으면 지금 위치만)
    POST /api/answer           {id, choice, note}      사람에게 온 결정·보고에 답하기(ticket apply와 같은 규칙)
    POST /api/send             {text, title?, refs, priority}  Leader에게 새 지시(title 없으면 text 첫 줄)
    POST /api/cancel           {id, reason}            내가 보낸 지시 취소
    POST /api/note             {id, text}              티켓 진행 스레드에 글 이어 쓰기(issue #46)
    POST /api/pause|resume     {module, reason}        모듈 멈춤·재개(issue #27)
    POST /api/instance_pause|instance_resume {reason}  인스턴스 전체 멈춤·다시 켜기(issue #448) — 멈춘 동안
                               send·answer 응답에 notice("다시 켜야 처리돼요"), /api/summary에 paused
    GET  /api/nodes            노드 목록에서 지금 층의 노드 ID와 바로 아래 자식 층(issue #78)
    GET  /api/inner/board?node=<노드 ID>          안쪽 층의 보드 — 읽기 전용(이 층의 자손 노드만)
    GET  /api/inner/ticket/<id>?node=<노드 ID>    안쪽 층의 티켓 상세 — 읽기 전용

모든 처리는 사람(@outer) 이름으로 엔진 API를 그대로 부른다 — 권한 규칙은 엔진이 지킨다.
POST는 X-Taskforce 헤더와 JSON 본문을 요구하고 Host를 확인한다(다른 사이트가 브라우저를 통해 보내는 요청 차단).

하위 경로(issue #49): `--base-path /tftf`나 앞단이 주는 `X-Forwarded-Prefix`가 있으면 화면의 API 주소가 그 아래에 붙는다.
요청 경로는 그 접두어가 붙어 와도(앞단이 그대로 넘김) 떼어 와도(허브) 된다. `--allow-host`로 허용 Host를 더한다.
허브를 거친 처리(X-Taskforce-Via: hub)는 티켓 진행 스레드와 관찰 기록(human.via_hub)에 "허브 경유"로 남긴다.
board·summary·act는 명령줄 `taskforce ticket board|summary|cancel …`(issue #79)도 그대로 쓴다.
"""
import base64
import json
import os
import re
import shutil
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import humanboard, nodes
from .core import Engine, TFError
from .sdk.claude import claude_quota
from .store import TITLE_MAX

HOST = "127.0.0.1"
DONE_PER_MODULE = 5
MINE_LIMIT = 20
EVENTS_WAIT = 25.0
TERMINAL = ("done", "dropped", "cancelled")
LIVE_ON = ["ticket", "blocker", "module", "deadline"]
_TID = re.compile(r"^(?:[A-Za-z0-9_-]+\.)?[A-Z][A-Z0-9]*-\d+$")
_PREFIX = re.compile(r"^(/[A-Za-z0-9._~-]+)*$")


def norm_prefix(p):
    """하위 경로 접두어를 '/a/b' 꼴로(없으면 ''). 쓸 수 없는 글자가 있으면 ValueError."""
    p = "/" + (p or "").strip().strip("/") if (p or "").strip().strip("/") else ""
    if not _PREFIX.match(p):
        raise ValueError(f"하위 경로에 쓸 수 없는 글자가 있어요: {p!r}")
    return p


def short_title(text):
    """사람이 쓴 지시의 제목 — 첫 줄(마크다운 머리 기호는 뗀다), 길면 자른다(issue #105)."""
    first = next((x.strip().lstrip("#>*- ").strip() for x in text.splitlines() if x.strip()), "")
    first = " ".join(first.split()) or "사람의 지시"
    return first if len(first) <= TITLE_MAX else first[:TITLE_MAX - 1] + "…"


_ESC = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})
_SEP = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_LI = re.compile(r"^\s*(?:([-*])|\d+[.)])\s+(.*)$")


def _inline(s):
    s = s.translate(_ESC)
    parts = re.split(r"(`[^`]+`)", s)  # 코드 안은 굵게를 보지 않는다
    return "".join(f"<code>{p[1:-1]}</code>" if p.startswith("`") and p.endswith("`") and len(p) > 1
                   else re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", p) for p in parts)


def _cells(line):
    line = line.strip()
    line = line[1:] if line.startswith("|") else line
    line = line[:-1] if line.endswith("|") else line
    return [c.strip() for c in line.split("|")]


def md(text):
    """보고서 본문 마크다운을 HTML로(issue #74) — 제목·목록·표·코드·굵게만. 모든 글자는 먼저 이스케이프한다."""
    lines, out, i = (text or "").splitlines(), [], 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith("```"):
                j += 1
            out.append("<pre><code>" + "\n".join(lines[i + 1:j]).translate(_ESC) + "</code></pre>")
            i = j + 1
        elif m := re.match(r"^(#{1,6})\s+(.*)$", ln):
            out.append(f"<h4>{_inline(m.group(2))}</h4>")  # 카드 안이라 크기는 한 단계로
            i += 1
        elif ln.lstrip().startswith("|") and i + 1 < len(lines) and _SEP.match(lines[i + 1]):
            head, rows, i = _cells(ln), [], i + 2
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            out.append('<div class="tbl"><table><thead><tr>' + "".join(f"<th>{_inline(c)}</th>" for c in head)
                       + "</tr></thead><tbody>" + "".join(
                           "<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
                       + "</tbody></table></div>")
        elif m := _LI.match(ln):
            tag, items = ("ul" if m.group(1) else "ol"), []
            while i < len(lines) and (m := _LI.match(lines[i])) and (m.group(1) is not None) == (tag == "ul"):
                items.append(f"<li>{_inline(m.group(2))}</li>")
                i += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
        elif not ln.strip():
            i += 1
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,6}\s|```)", lines[i].lstrip()) \
                    and not _LI.match(lines[i]) and not (lines[i].lstrip().startswith("|") and i + 1 < len(lines)
                                                          and _SEP.match(lines[i + 1])):
                para.append(_inline(lines[i]))
                i += 1
            out.append("<p>" + "<br>".join(para) + "</p>")
    return "".join(out)


def _row(e, r):
    blocked = e.store.open_blockers(r["id"]) if r["status"] not in TERMINAL else []
    wake = None  # 기다리는 알림은 늦어도 이때 깨운다 — 그 모듈의 가장 오래된 알림 + fyi_wait(issue #268)
    if r["fyi"] and r["status"] == "todo":
        wake = e.store.db.execute("SELECT MIN(created_at) FROM tickets WHERE to_addr=? AND status='todo' AND fyi=1",
                                  (r["to_addr"],)).fetchone()[0] + e.cfg["fyi_wait"]
    return {"id": r["id"], "from": r["from_addr"], "to": r["to_addr"], "kind": r["kind"], "priority": r["priority"],
            "status": r["status"], "title": r["title"], "trace": r["trace"],
            "fyi": bool(r["fyi"]), "fyi_wake_at": wake,
            "progress": r["progress"], "progress_at": r["progress_at"],
            "blocked_by": blocked, "result": r["result"], "created_at": r["created_at"], "updated_at": r["updated_at"]}


def column(t):
    """보드의 열 — todo / doing / blocked(막힘·멈춤) / closed(끝남)."""
    if t["status"] in TERMINAL:
        return "closed"
    if t["status"] == "paused" or t["status"] == "todo" and t["blocked_by"]:
        return "blocked"
    return t["status"]


def board(e):
    db = e.store.db
    cols = ("todo", "doing", "blocked", "closed")
    mods = {"/" + m["id"]: {"address": "/" + m["id"], "summary": m["manifest"].get("summary", ""),
                            "paused": e.paused(m["id"]) or False, **{c: [] for c in cols}} for m in e.store.modules()}
    # 대기 이유를 보이게 — 동시 실행 상한, 환경 실패로 쉬는 중이면 backoff(issue #284)
    for d in e.directory():
        if d["address"] in mods:
            mods[d["address"]].update({k: d[k] for k in ("concurrency", "backoff_until", "backoff_attempt") if k in d})
    for r in db.execute("SELECT * FROM tickets WHERE status IN ('todo','doing','paused') AND to_addr NOT IN ('@up','@up:AU') "
                        "ORDER BY priority, created_at"):
        t = _row(e, r)
        # 모듈이 아닌 주소(빠진 모듈 등)도 보이게 — 멈춤 버튼은 없다(paused=None)
        mods.setdefault(t["to"], {"address": t["to"], "summary": "", "paused": None, **{c: [] for c in cols}})
        mods[t["to"]][column(t)].append(t)
    for addr, m in mods.items():
        m["closed"] = [_row(e, r) for r in db.execute(
            "SELECT * FROM tickets WHERE to_addr=? AND status IN ('done','dropped','cancelled') "
            "ORDER BY updated_at DESC LIMIT ?", (addr, DONE_PER_MODULE))]
    inbox = []
    for r in db.execute("SELECT * FROM tickets WHERE to_addr IN ('@up','@up:AU') AND status IN ('todo','doing') "
                        "ORDER BY priority, created_at"):
        t = _row(e, r)
        t.update(body=r["body"], data=json.loads(r["data"]), md=md(r["body"]),
                 choices=humanboard.choices(dict(r)),
                 via="AU 직통" if r["to_addr"] == "@up:AU" else r["from_addr"],
                 attachments=[a["hash"] for a in db.execute(  # 보고서 HTML 등(issue #102)
                     "SELECT hash FROM ticket_attachments WHERE ticket_id=? ORDER BY rowid", (r["id"],))])
        inbox.append(t)
    mine = [_row(e, r) for r in db.execute(
        "SELECT * FROM tickets WHERE from_addr='@outer' ORDER BY created_at DESC LIMIT ?", (MINE_LIMIT,))]
    return {"layer": e.cfg["layer"], "leader": e.cfg["leader"], "now": time.time(),
            "modules": list(mods.values()), "inbox": inbox, "mine": mine,
            "claude_quota": claude_quota()}  # 같은 계정 claude 사용량 — 없으면 None(issue #186)


STATUS_GROUPS = {"open": ("todo", "doing", "paused"), "closed": TERMINAL}
TICKETS_LIMIT, TICKETS_MAX = 20, 100


def _cursor(r):
    return base64.urlsafe_b64encode(json.dumps([r["updated_at"], r["id"]]).encode()).decode()


def tickets(e, to=None, statuses=None, before=None, limit=TICKETS_LIMIT):
    """티켓 목록 한 페이지(issue #87) — updated_at 최신순(같으면 id). next를 before로 넘기면 이어 준다.
    커서는 (updated_at, id)라 그 사이 새 티켓이 생겨도 겹치거나 빠지지 않는다."""
    if not 1 <= limit <= TICKETS_MAX:
        raise TFError(f"--limit은 1~{TICKETS_MAX}이어야 해요")
    where, args = [], []
    if to:
        where.append("to_addr=?")
        args.append(to)
    if statuses:
        want = set()
        for s in statuses:
            if s not in STATUS_GROUPS and s not in STATUS_GROUPS["open"] + TERMINAL:
                raise TFError(f"모르는 상태예요: {s}")
            want.update(STATUS_GROUPS.get(s, (s,)))
        where.append(f"status IN ({','.join('?' * len(want))})")
        args += sorted(want)
    if before:
        try:
            u, tid = json.loads(base64.urlsafe_b64decode(before.encode()))
            u, tid = float(u), str(tid)
        except (ValueError, TypeError):
            raise TFError("잘못된 커서예요")
        where.append("(updated_at < ? OR (updated_at = ? AND id < ?))")
        args += [u, u, tid]
    rows = e.store.db.execute("SELECT * FROM tickets" + (" WHERE " + " AND ".join(where) if where else "")
                              + " ORDER BY updated_at DESC, id DESC LIMIT ?", (*args, limit + 1)).fetchall()
    return {"tickets": [_row(e, r) for r in rows[:limit]], "next": _cursor(rows[limit - 1]) if len(rows) > limit else None}


def summary(e):
    """허브의 인스턴스 카드에 쓰는 요약 — 사람 대기(UP) 수, 처리 중(doing) 수."""
    n = lambda q: e.store.db.execute(q).fetchone()[0]  # noqa: E731
    return {"layer": e.cfg["layer"], "now": time.time(),
            "inbox": n("SELECT COUNT(*) FROM tickets WHERE to_addr IN ('@up','@up:AU') AND status IN ('todo','doing')"),
            "doing": n("SELECT COUNT(*) FROM tickets WHERE status='doing'"),
            "paused": e.instance_paused()}  # 인스턴스 전체 멈춤(issue #448) — 아니면 None


def ticket(e, tid):
    """티켓 상세 — 화면이 그리도록 body·result의 마크다운을 HTML로 바꾼 것(md·result_md)도 싣는다."""
    t = e.get("@outer", tid)
    return {**t, "md": md(t["body"]), "result_md": md(t["result"]) if t["result"] else ""}


AGENT_MODULE = "taskforce.sdk.agent_module"


def _agent_conf(e, mid):
    m = e.store.module(mid)
    if not m:
        raise TFError(f"{mid} 모듈이 없어요")
    p = os.path.join(m["root"], "agent.toml")
    conf = {}
    if os.path.exists(p):
        with open(p, "rb") as f:
            conf = tomllib.load(f)
    return m, p, conf


def module_info(e, mid):
    """사람 창구가 보는 모듈 하나의 설정과 시스템 프롬프트(issue #382) — 실행 때 SDK가 만드는 것과 같다.
    models: 받는 종류별로 실제 쓸 backend·모델(model None = 인스턴스 기본 TF_AGENT_MODEL 또는 CLI 기본).
    model_choices: set-model로 고를 수 있는 값(issue #391) — ""(기본) + backend가 받는 별칭. 엔진이 목록을 모르는 backend면 choices None(아무 이름).
    SDK 에이전트 모듈이 아니면(run.command가 다름) agent·models·model_choices·system_prompt는 None."""
    from .sdk import agent_module as am
    m, _, conf = _agent_conf(e, mid)
    run = m["manifest"]["run"]
    out = {"module": mid, "home": m["root"], "run": {k: run.get(k) for k in ("command", "mode", "timeout", "concurrency")},
           "accepts": sorted(m["manifest"]["accepts"]), "timers": e.timers(mid), "paused": e.paused(mid),
           "agent": None, "models": None, "model_choices": None, "system_prompt": None}
    if AGENT_MODULE not in run["command"]:
        return out
    p, role = os.path.join(m["root"], "MODULE.md"), ""
    if os.path.exists(p):  # SDK main()처럼 그대로 읽는다(다듬지 않음)
        with open(p, encoding="utf-8") as f:
            role = f.read()
    models = {}
    for k in out["accepts"]:
        backend = am.backend_for(conf, k)
        models[k] = {"backend": backend, "model": (conf.get("models") or {}).get(k)
                     or (conf.get("model") if backend == conf.get("backend", "claude") else None)}
    backend = conf.get("backend", "claude")  # set-model이 고치는 맨 위 model의 backend
    choices = am.MODEL_CHOICES.get(backend)
    return {**out, "agent": conf, "models": models,
            "model_choices": {"backend": backend, "choices": ["", *choices] if choices else None,
                              "backends": {b: _backend_choices(conf, b) for b in am.BACKENDS}},
            "system_prompt": am.system_prompt(role, e.rules("/" + mid)["text"])}


def _backend_choices(conf, b):
    """backend 하나의 고를 목록(issue #432) — models: 모델마다 effort 단계(None = effort 없음, [""]은 CLI 기본 모델),
    엔진이 모델을 모르면 None(아무 이름) · efforts: 목록에 없는 모델 이름의 effort 단계 · error: 이 backend로 못 도는 이유."""
    from .sdk import agent_module as am
    models = am.MODEL_CHOICES.get(b)
    err = am.backend_error({**conf, "backend": b, "backends": {}}, None) or (
        None if shutil.which(b) else f"{b} CLI가 이 기기에 없어요")
    return {"models": [{"model": x, "efforts": list(v) if v else None}
                       for x, v in [("", am.EFFORTS.get(b)), *models.items()]] if models else None,
            "efforts": list(am.EFFORTS[b]) if b in am.EFFORTS else None, "error": err}


SET_KEYS = ("backend", "model", "effort")  # set-model이 고치는 agent.toml 맨 위 값(issue #382·#432)


def _plan(e, mid, backend=None, model=None, effort=None):
    """모듈 하나를 바꾼 뒤 값을 미리 계산한다 — 쓰지 않는다. None = 그대로, "" = 기본(줄을 지움).
    backend가 바뀌면 model·effort는 따로 주지 않는 한 그 backend 기본으로 돌아간다. 고른 effort를 새 모델이 못 받으면 기본으로."""
    from .sdk import agent_module as am
    m, p, conf = _agent_conf(e, mid)
    if AGENT_MODULE not in m["manifest"]["run"]["command"]:
        raise TFError(f"{mid}는 SDK 에이전트 모듈이 아니라 모델을 바꿀 수 없어요")
    before = {k: conf.get(k) for k in SET_KEYS}
    after = dict(before)
    if backend is not None and (backend or "claude") == (before["backend"] or "claude"):
        backend = None  # 이미 그 backend(적은 것·기본 claude) — 그대로
    if backend is not None:
        after = {"backend": None, "model": None, "effort": None}
    for k, v in (("backend", backend), ("model", model), ("effort", effort)):
        if v is not None:
            after[k] = v or None
    b = after["backend"] or "claude"
    if b not in am.BACKENDS:
        raise TFError(f"backend {b!r}는 모르는 값이에요. 고를 수 있는 값: {', '.join(am.BACKENDS)}")
    if err := am.backend_error({**conf, "backend": b}, None):
        raise TFError(f"{mid}: {err}")
    if not re.fullmatch(r"[\w.:\[\]/-]*", after["model"] or ""):
        raise TFError(f"모델 이름 {after['model']!r}에 쓸 수 없는 글자가 있어요")
    levels = am.efforts_for(b, after["model"] or "")
    if after["effort"] and after["effort"] not in (levels or ()):
        if effort:
            raise TFError(f"{b} {after['model'] or '기본 모델'}에는 effort {effort!r}를 고를 수 없어요"
                          + (f" — 고를 수 있는 값: {', '.join(levels)}" if levels else " — effort 없음"))
        after["effort"] = None
    bs, ms = conf.get("backends") or {}, conf.get("models") or {}
    kept = [{"module": mid, "kind": k, "backend": bs.get(k), "model": ms.get(k)} for k in sorted({*bs, *ms})]
    return {"module": mid, "path": p, "before": before, "after": after, "changed": after != before, "kept_by_kind": kept}


def _write(plan):
    """agent.toml 맨 위의 backend·model·effort를 plan의 after로 고쳐 쓴다 — 나머지 줄은 그대로."""
    p, after = plan["path"], plan["after"]
    lines = open(p, encoding="utf-8").read().splitlines() if os.path.exists(p) else []
    top = next((i for i, x in enumerate(lines) if x.lstrip().startswith("[")), len(lines))
    lines = [x for i, x in enumerate(lines) if i >= top or not re.match(r"\s*(backend|model|effort)\s*=", x)]
    top = next((i for i, x in enumerate(lines) if x.lstrip().startswith("[")), len(lines))
    lines[top:top] = [f'{k} = "{after[k]}"' for k in SET_KEYS if after[k]]
    text = "\n".join(lines) + "\n"
    if {k: tomllib.loads(text).get(k) for k in SET_KEYS} != after:
        raise TFError("agent.toml을 고친 결과를 읽을 수 없어 바꾸지 않았어요")
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(p + ".tmp", p)


def _result(plan):
    return {k: plan[k] for k in ("module", "before", "after", "changed", "kept_by_kind")}


def set_model(e, mid, model=None, user=None, via=None, backend=None, effort=None):
    """사람 권한으로 agent.toml 맨 위의 backend·model·effort를 바꾼다(issue #382·#432) — 빈 값이면 줄을 지워 기본으로.
    다음 실행부터 적용된다(SDK가 실행마다 agent.toml을 읽는다). module.model_set에 누가·전·후를 남긴다.
    kept_by_kind: [backends]·[models]에 종류별로 따로 적혀 이 변경 뒤에도 남는 값."""
    plan = _plan(e, mid, backend, model, effort)
    if plan["changed"]:
        _write(plan)
        e.event("module.model_set", module=mid, by="@outer", before=plan["before"], after=plan["after"],
                user=user or None, via=via)
    return {**_result(plan), "model": plan["after"]["model"], "applies": "다음 실행부터"}


def set_all(e, backend=None, model=None, effort=None, user=None, via=None, dry_run=False):
    """층의 SDK 에이전트 모듈 전부에 같은 set-model을 차례로 적용한다(issue #432). 하나라도 거절되면 아무것도 바꾸지 않는다.
    dry_run이면 바꾸지 않고 같은 결과(모듈별 전·후, 그대로인 모듈, 빠진 스크립트 모듈, 종류별로 남는 값)만 돌려준다."""
    plans, skipped = [], []
    for m in e.store.modules():
        if AGENT_MODULE in m["manifest"]["run"]["command"]:
            plans.append(_plan(e, m["id"], backend, model, effort))
        else:
            skipped.append(m["id"])
    if not dry_run:
        for plan in plans:
            if plan["changed"]:
                _write(plan)
                e.event("module.model_set", module=plan["module"], by="@outer", before=plan["before"],
                        after=plan["after"], user=user or None, via=via, all=True)
    return {"dry_run": dry_run, "changed": [_result(x) for x in plans if x["changed"]],
            "unchanged": [x["module"] for x in plans if not x["changed"]], "skipped": skipped,
            "kept_by_kind": [k for x in plans for k in x["kept_by_kind"]],
            "applies": "바꾸지 않음(미리보기)" if dry_run else "다음 실행부터"}


def _brief(n):
    return {k: n.get(k) for k in ("id", "path", "parent", "alive", "alive_at")}


def tree(e, node=None):
    """노드 목록에서 지금 층(node가 있으면 그 안쪽 노드)의 경로와 바로 아래 자식들(issue #78)."""
    rows = nodes.listing(all_=True)
    me = nodes.node_id(e)
    node = node or me
    by = {n["id"]: n for n in rows}
    crumbs, cur = [node], node
    while cur != me and cur in by and by[cur].get("parent") and by[cur]["parent"] not in crumbs:
        cur = by[cur]["parent"]
        crumbs.insert(0, cur)
    return {"self": me, "node": node, "crumbs": crumbs, "children": [_brief(n) for n in nodes.children(rows, node)]}


def inner(e, node):
    """안쪽 층의 엔진(읽기 전용으로만 쓴다) — node가 지금 층의 자손일 때만. 아니면 TFError."""
    rows = nodes.listing(all_=True)
    n = next((x for x in rows if x["id"] == node), None)
    if not n or not nodes.is_below(rows, node, nodes.node_id(e)):
        raise TFError(f"이 층 아래의 노드가 아니에요: {node}")
    return Engine(n["path"])


def inner_board(e, node):
    """안쪽 층의 보드 — 보기만 한다(처리 버튼 없음, POST도 받지 않음)."""
    return {**board(inner(e, node)), **tree(e, node), "readonly": True}


def act(e, action, data, via=None):
    """처리 하나 — 사람(@outer) 이름으로 엔진을 부른다. 실패는 TFError.
    via({"user": ...})가 있으면 허브를 거친 처리 — 처리한 티켓의 스레드와 관찰 기록에 "허브 경유"를 남긴다."""
    r = _act(e, action, data)
    if action in ("send", "answer") and isinstance(r, dict) and e.instance_paused():
        r["notice"] = e.INSTANCE_PAUSED_NOTICE  # 받아 두고 알린다 — 다시 켜면 처리된다(issue #448)
    if via is not None:
        record_via(e, via.get("via") or "hub", via.get("user") or "", action, r)
    return r


def record_via(e, name, user, action, r):
    """다른 창구를 거친 사람 처리를 남긴다 — 허브(name="hub")나 `human --via <이름>`(issue #79).
    처리한 티켓의 스레드에 "<이름> 경유"를, 관찰 기록 human.via_hub(via 필드에 이름)를 남긴다."""
    tid = r.get("id") if isinstance(r, dict) else None
    label = "허브" if name == "hub" else name
    what = action + (f" {r['choice']}" if action == "answer" and isinstance(r, dict) and "choice" in r else "")
    if tid and e.store.ticket(tid):
        if name.startswith("peer:"):  # 다른 인스턴스가 @peer로 넣은 지시(issue #505)
            text = f"다른 인스턴스 {name[5:]}" + (f"({user})" if user else "") + "가 보냄(@peer)"
        else:
            text = f"사람(@outer)이 {label} 경유로 처리: {what}" + (f" — {user}" if user else "")
        with e.lock, e.store.tx():
            e.system_note(tid, text)
    e.event("human.via_hub", via=name, action=action, ticket=tid,
            module=r.get("module") if isinstance(r, dict) else None, user=user or None)


def _act(e, action, data):
    if action == "answer":
        t = e.store.ticket(str(data.get("id", "")))
        if not t or t["to_addr"] not in ("@up", "@up:AU"):
            raise TFError("사람에게 온 티켓이 아니에요")
        c, how = humanboard.answer(e, t["id"], data.get("choice"), data.get("note", ""))
        if c == "건너뜀":
            raise TFError(how)
        return {"id": t["id"], "choice": c, "done": how}
    if action == "send":
        text = (data.get("text") or "").strip()
        if not text:
            raise TFError("지시 내용이 비어 있어요")
        if not e.cfg["leader"]:
            raise TFError("이 층엔 Leader가 없어요(프로필 worker, issue #331) — 받을 모듈에 직접 보내요")
        refs = [r for r in (data.get("refs") or []) if r]
        title = (data.get("title") or "").strip() or short_title(text)
        tid = e.send("@outer", e.cfg["leader"], "directive", text, title=title,
                     data={"text": text, **({"refs": refs} if refs else {})},
                     priority=data.get("priority") or None, refs=refs, attachments=data.get("attachments"))
        return {"id": tid}
    if action == "cancel":
        t = e.cancel("@outer", str(data.get("id", "")), data.get("reason", ""))
        return {"id": t["id"], "status": t["status"]}
    if action == "note":
        return e.note("@outer", str(data.get("id", "")), data.get("text", ""))
    if action in ("pause", "resume"):
        return getattr(e, action)("@outer", str(data.get("module", "")).lstrip("/"), data.get("reason", ""))
    if action in ("instance_pause", "instance_resume"):  # 인스턴스 전체(issue #448)
        return getattr(e, action.split("_")[1] + "_instance")("@outer", data.get("reason", ""))
    raise TFError(f"모르는 처리예요: {action}")


class _Handler(BaseHTTPRequestHandler):
    server_version = "taskforce-dashboard"

    def log_message(self, fmt, *args):  # 요청마다 찍지 않는다
        pass

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def _attachment(self, data):
        """첨부 보기(issue #102) — HTML이면 화면에 열되 sandbox(따로 떨어진 출처)로, 첨부 속 스크립트가
        대시보드 이름으로 답하기·지시를 보내지 못하게 한다. 나머지는 내려받기."""
        html = data.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html"))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8" if html else "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
        if not html:
            self.send_header("Content-Disposition", "attachment")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"} or host in self.server.allow_hosts

    def _prefix(self):
        """화면이 API를 부를 접두어 — 앞단이 준 X-Forwarded-Prefix가 우선, 없으면 --base-path."""
        try:
            return norm_prefix(self.headers.get("X-Forwarded-Prefix")) or self.server.base_path
        except ValueError:
            return self.server.base_path

    def _route(self):
        """(경로, 쿼리) — 접두어가 붙어 오면 뗀다."""
        u = urlsplit(self.path)
        path = u.path
        for p in {self.server.base_path, self._prefix()} - {""}:
            if path == p or path.startswith(p + "/"):
                path = path[len(p):] or "/"
                break
        return path, parse_qs(u.query)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "허용되지 않은 Host예요"})
        e = self.server.engine
        path, q = self._route()
        try:
            if path in ("/", "/index.html"):
                page = PAGE.replace("__BASE__", json.dumps(self._prefix()))
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            if path == "/api/board":
                return self._send(200, board(e))
            if path == "/api/summary":
                return self._send(200, summary(e))
            if path == "/api/nodes":
                return self._send(200, tree(e))
            node = q.get("node", [""])[0]
            if path == "/api/inner/board":
                return self._send(200, inner_board(e, node))
            m = re.match(r"^/api/inner/ticket/([^/?]+)$", path)
            if m and _TID.match(m.group(1)):
                return self._send(200, ticket(inner(e, node), m.group(1)))
            if path == "/api/events":
                since = q.get("since", [None])[0]
                try:
                    since = int(since) if since not in (None, "") else None
                except ValueError:
                    return self._send(400, {"error": "since는 숫자여야 해요"})
                return self._send(200, e.subscribe("@outer", since, LIVE_ON, timeout=self.server.events_wait))
            m = re.match(r"^/api/ticket/([^/?]+)$", path)
            if m and _TID.match(m.group(1)):
                return self._send(200, ticket(e, m.group(1)))
            m = re.match(r"^/api/attachment/(sha256:[0-9a-f]{64})$", path)
            if m:
                return self._attachment(e.attach_get("@outer", m.group(1)))
            return self._send(404, {"error": "없는 경로예요"})
        except TFError as ex:
            return self._send(400, {"error": str(ex)})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "허용되지 않은 Host예요"})
        if self.headers.get("X-Taskforce") != "dashboard" or \
                not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._send(403, {"error": "대시보드 화면에서 보낸 요청이 아니에요"})
        m = re.match(r"^/api/(answer|send|cancel|note|pause|resume|instance_pause|instance_resume)$", self._route()[0])
        if not m:
            return self._send(404, {"error": "없는 경로예요"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"error": "본문이 JSON 객체가 아니에요"})
        via = {"user": (self.headers.get("X-Taskforce-User") or "")[:200]} \
            if self.headers.get("X-Taskforce-Via") == "hub" else None
        try:
            return self._send(200, act(self.server.engine, m.group(1), data, via))
        except TFError as ex:
            return self._send(400, {"error": str(ex)})


class Dashboard(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, engine, port=8787, base_path="", allow_hosts=(), events_wait=EVENTS_WAIT):
        self.engine = engine
        self.base_path = norm_prefix(base_path)
        self.allow_hosts = set(allow_hosts or ())
        self.events_wait = events_wait
        super().__init__((HOST, port), _Handler)

    @property
    def url(self):
        return f"http://{HOST}:{self.server_address[1]}{self.base_path}/"


PAGE = r"""<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>taskforce 대시보드</title><style>
:root{--bg:#f6f6f3;--card:#fff;--ink:#1d1d1f;--sub:#62666b;--line:#e2e2dd;--soft:#f0f0ec;--acc:#2f6fed;--acc-soft:#e8f0ff;--ok:#1f8a5b;--warn:#b7791f;--bad:#c53030}
@media (prefers-color-scheme: dark){:root{--bg:#131315;--card:#1c1c1f;--ink:#ececee;--sub:#a2a2aa;--line:#2f2f35;--soft:#25252a;--acc:#7ea6ff;--acc-soft:#1c2740;--ok:#6fd3a0;--warn:#f6c26b;--bad:#ff8a8a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Noto Sans KR",sans-serif;overflow-wrap:anywhere}
.wrap{max-width:1280px;margin:0 auto;padding:24px 18px 80px}h1{font-size:22px;margin:4px 0}h2{font-size:17px;margin:0 0 8px}h3{font-size:15px;margin:14px 0 4px}.sub{color:var(--sub);font-size:12.5px}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-top:16px}
.tag{font-size:11.5px;padding:1px 8px;border-radius:999px;background:var(--acc-soft);color:var(--acc);font-weight:700;white-space:nowrap}
.tag.warn{background:transparent;border:1px solid var(--warn);color:var(--warn)}.tag.bad{background:transparent;border:1px solid var(--bad);color:var(--bad)}
.grid{display:grid;grid-template-columns:minmax(150px,18%) repeat(4,minmax(0,1fr));gap:8px;padding:8px 0;border-bottom:1px solid var(--line)}
.grid.head{color:var(--sub);font-size:12px;font-weight:700;padding-top:0}.colh{display:none}
.mod{font-weight:800}.t{display:block;border:1px solid var(--line);border-radius:10px;padding:5px 8px;margin:0 0 6px;cursor:pointer;background:var(--card)}
.t:hover{border-color:var(--acc)}.id{font-weight:800;color:var(--acc);margin-right:4px;cursor:pointer}.t .pg,.pg{display:block;color:var(--ok);font-size:12.5px}.t .tt{display:block;font-size:12.5px;color:var(--sub)}
.card{border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin-top:10px;min-width:0}
details.card>summary{cursor:pointer;list-style:none}details.card>summary::-webkit-details-marker{display:none}
details.card>summary .tt{display:block;font-weight:700;margin-top:2px}details.card>summary .ttl,.ttl{font-size:16px;line-height:1.45}details.card>summary::after{content:"펼치기 ▾";color:var(--acc);font-size:12.5px;font-weight:700}
details.card[open]>summary::after{content:"접기 ▴"}.card dd.md{white-space:normal}
.md h4{font-size:14px;margin:10px 0 2px}.md p,.md ul,.md ol{margin:4px 0}.md ul,.md ol{padding-left:20px}
code{background:var(--soft);border-radius:4px;padding:0 3px;font-size:12.5px}.md pre{white-space:pre;overflow-x:auto;overflow-wrap:normal}.md pre code{padding:0;background:none}
.tbl{max-width:100%;overflow-x:auto;margin:6px 0}.md table{border-collapse:collapse;font-size:12.5px}.md th,.md td{border:1px solid var(--line);padding:3px 8px;text-align:left;vertical-align:top;overflow-wrap:normal;word-break:keep-all}
#top{position:sticky;top:0;z-index:5;background:var(--bg);display:flex;flex-wrap:wrap;gap:4px 14px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line)}
#top a{color:var(--acc);font-weight:700;text-decoration:none}section{scroll-margin-top:56px}.card dt{font-weight:700;color:var(--sub);font-size:12px;margin-top:4px}.card dd{margin:0;white-space:pre-wrap}
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.chips label{cursor:pointer;font-size:13px;border:1px solid var(--line);border-radius:999px;padding:3px 11px}
.chips input{display:none}.chips label:has(input:checked){border-color:var(--acc);background:var(--acc-soft);color:var(--acc);font-weight:800}
textarea,input[type=text],select{width:100%;font:inherit;color:var(--ink);background:var(--soft);border:1px solid var(--line);border-radius:8px;padding:6px 8px}textarea{min-height:52px}
button{font:inherit;font-weight:700;border:0;border-radius:8px;padding:6px 14px;cursor:pointer;background:var(--acc);color:#fff}button.ghost{background:transparent;color:var(--acc);border:1px solid var(--acc);padding:2px 10px;font-size:12px}
.row{display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap}.mine{display:grid;grid-template-columns:110px minmax(0,1fr) 120px minmax(0,1fr) 70px;gap:8px;padding:6px 0;border-bottom:1px solid var(--line)}
#msg{position:fixed;right:16px;bottom:16px;background:var(--ink);color:var(--bg);padding:8px 14px;border-radius:10px;display:none;z-index:20}
#detail{position:fixed;inset:0;background:rgba(0,0,0,.4);display:none;align-items:flex-start;justify-content:center;padding:40px 16px;overflow:auto;z-index:10}
#detail .box{background:var(--card);border-radius:14px;padding:18px 20px;max-width:820px;width:100%}pre{white-space:pre-wrap;background:var(--soft);border-radius:8px;padding:8px;font-size:12.5px;margin:4px 0;overflow-wrap:anywhere}
.log{font-size:12.5px;border-top:1px solid var(--line);padding:4px 0}.th{border-left:3px solid var(--line);padding:2px 10px;margin:6px 0}.th.error{border-color:var(--bad)}.th.note{border-color:var(--acc)}
.th.progress{border-color:var(--ok)}.th .who{font-weight:700;font-size:12.5px}.th .txt{white-space:pre-wrap;font-size:13px}.th.system .txt{color:var(--sub)}
.node.off{opacity:.5}.live{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--sub);margin-right:4px}.live.on{background:var(--ok)}
@media (max-width:640px){
 .wrap{padding:12px 10px 80px}section{padding:12px;border-radius:12px;margin-top:12px}h1{font-size:19px}
 .grid,.mine{display:block}.grid.head{display:none}.grid>div:not(:first-child):empty{display:none}.colh{display:block;color:var(--sub);font-size:12px;font-weight:700;margin-top:6px}
 .grid>div:first-child{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
 button,.chips label,select,input[type=text]{min-height:44px}button.ghost{min-height:44px;padding:6px 14px;font-size:14px}.chips label{display:flex;align-items:center;padding:6px 14px}
 .t{padding:10px 12px;min-height:44px}.id{display:inline-block;min-height:44px;line-height:44px}.row>button{flex:1}
 #detail{padding:0;background:var(--card)}#detail .box{border-radius:0;max-width:none;min-height:100%;padding:14px 14px 80px}
 #detail .close{position:sticky;top:0;z-index:2}#msg{left:10px;right:10px;text-align:center}
}
</style></head><body><div class="wrap">
<span class="tag" id="layer"></span> <span class="sub"><span class="live" id="live"></span><span id="upd"></span></span>
<h1>taskforce 대시보드</h1><p class="sub">티켓 진행 상태를 보고, 사람에게 온 결정·보고에 답하고, Leader에게 지시를 보내요. 바뀌면 저절로 새로 고쳐요.</p>
<nav id="top"><span id="counts" class="sub"></span><a href="#s-inbox">inbox</a><a href="#s-board">보드</a><a href="#s-send">새 지시</a><a href="#s-mine">내 지시</a><a href="#s-nodes">안쪽 층</a></nav>
<section id="s-inbox"><h2>사람 inbox <span class="sub" id="inbox-n"></span></h2><div id="inbox"></div></section>
<section><h2>지금 하는 중 <span class="sub" id="doing-n"></span></h2><div id="doing"></div></section>
<section id="s-send"><h2>새 지시 → <span id="leader"></span></h2><textarea id="d-text" placeholder="무엇을, 왜"></textarea>
<div class="row"><input type="text" id="d-refs" placeholder="참고 티켓(쉼표로, 선택)" style="max-width:260px">
<select id="d-pri" style="max-width:120px"><option value="">우선순위</option><option>P0</option><option>P1</option><option>P2</option><option>P3</option></select>
<button onclick="sendDirective()">보내기</button></div></section>
<section id="s-board"><h2>보드</h2><div class="grid head"><div>모듈</div><div>할 일(todo)</div><div>하는 중(doing)</div><div>막힘</div><div>끝남(최근)</div></div><div id="board"></div></section>
<section id="s-mine"><h2>내가 보낸 지시</h2><div id="mine"></div></section>
<section id="s-nodes"><h2>안쪽 층 <span class="sub">보기만 해요 — 사람 판단이 필요한 일은 @up으로 이 층 inbox에 올라와요</span></h2><div id="crumbs" class="row"></div><div id="nodes" class="row"></div><div id="inner"></div></section>
</div><div id="detail" onclick="if(event.target===this)closeDetail()"><div class="box" id="detail-box"></div></div><div id="msg"></div>
<script>
const B=__BASE__;
const H={'Content-Type':'application/json','X-Taskforce':'dashboard'};
const csrf=()=>{const m=document.cookie.match(/(?:^|;\s*)tf_csrf=([^;]+)/);return m?decodeURIComponent(m[1]):''};
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ts=v=>v?new Date(v*1000).toLocaleString('ko-KR',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'';
const COLS=[['todo','할 일'],['doing','하는 중'],['blocked','막힘'],['closed','끝남(최근)']];
function toast(t){const m=document.getElementById('msg');m.textContent=t;m.style.display='block';clearTimeout(toast.h);toast.h=setTimeout(()=>m.style.display='none',3500)}
async function post(path,data){const h={...H},c=csrf();if(c)h['X-CSRF-Token']=c;
 const r=await fetch(B+'/api/'+path,{method:'POST',headers:h,body:JSON.stringify(data),credentials:'same-origin'});
 let j;try{j=await r.json()}catch(e){j={error:'응답을 읽지 못했어요('+r.status+')'}}
 if(!r.ok){toast('거절: '+j.error);throw new Error(j.error)}return j}
const nq=n=>n?`,'${esc(n)}'`:'';
const idl=(id,n)=>`<span class="id" onclick="event.preventDefault();event.stopPropagation();openTicket('${esc(id)}'${nq(n)})">${esc(id)}</span>`;
function chip(t,n){const b=t.blocked_by&&t.blocked_by.length?`<span class="tt">막힘: ${esc(t.blocked_by.join(', '))}</span>`:'';
 const st=['dropped','cancelled'].includes(t.status)?` <span class="tag warn">${esc(t.status)}</span>`:'';
 return `<a class="t" onclick="openTicket('${esc(t.id)}'${nq(n)})"><span class="id">${esc(t.id)}</span><span class="tag">${esc(t.kind)}</span> <span class="sub">${esc(t.priority)} · ${esc(t.from)}</span>${st}`+
  (t.title?`<span class="tt">${esc(t.title)}</span>`:'')+(t.progress?`<span class="pg">▶ ${esc(t.progress)} <span class="sub">${ts(t.progress_at)}</span></span>`:'')+b+'</a>'}
function renderCounts(d){const n=k=>d.modules.reduce((a,m)=>a+m[k].length,0);
 document.getElementById('counts').innerHTML=`사람 대기 <b>${d.inbox.length}</b> · 처리 중 <b>${n('doing')}</b> · 막힘 <b>${n('blocked')}</b>`}
let inboxKey='';
function renderInbox(items){const key=items.map(t=>t.id).join(',');document.getElementById('inbox-n').textContent=`(${items.length})`;
 if(key===inboxKey)return;inboxKey=key;const el=document.getElementById('inbox');
 if(!items.length){el.innerHTML='<p class="sub">대기 중인 것이 없어요.</p>';return}
 el.innerHTML=items.map(t=>{const at=t.attachments||[];
  const al=at.length?`<p>${at.map((h,i)=>`<a href="${B}/api/attachment/${esc(h)}" target="_blank" rel="noopener">첨부 ${i+1} 열기</a>`).join(' · ')}</p>`:'';
  return `<details class="card" data-id="${esc(t.id)}"><summary>${idl(t.id)}
  <span class="tag">${esc(t.kind)}</span> <span class="tag">${esc(t.priority)}</span> <b>${esc(t.via)}</b> <span class="sub">${ts(t.created_at)}</span>
  <span class="tt ttl">${esc(t.title)}</span></summary>
  ${al}${t.kind==='relay'?`<p class="sub">중계 부탁 — 고를 것이 없어요. 사람 창구가 인스턴스 <b>${esc((t.data||{}).instance)}</b>에 아래 지시문을 그대로 넘기고 받은 쪽 티켓 ID를 코멘트로 답해요(issue #504).</p><pre>${esc((t.data||{}).text)}</pre>`:''}<div class="md">${t.md||''}</div>
  <div class="chips">${t.choices.map(c=>`<label><input type="radio" name="c-${esc(t.id)}" value="${esc(c)}">${esc(c)}</label>`).join('')}</div>
  <textarea placeholder="결과·조건·코멘트"></textarea><div class="row"><button onclick="answer('${esc(t.id)}')">답하기</button></div></details>`}).join('')}
function renderDoing(mods){const all=mods.flatMap(m=>m.doing.map(t=>({...t,mod:m.address})));document.getElementById('doing-n').textContent=`(${all.length})`;
 document.getElementById('doing').innerHTML=all.length?all.map(chip).join(''):'<p class="sub">지금 도는 티켓이 없어요.</p>'}
function renderBoard(mods,n){return mods.map(m=>{const p=m.paused;
 const pb=n?(p?'<span class="tag bad">멈춤</span>':''):p===null?'':p?`<span class="tag bad">멈춤</span> <button class="ghost" onclick="toggle('${esc(m.address)}','resume')">재개</button><span class="sub">${esc(p.by||'')} ${esc(p.reason||'')}</span>`
  :`<button class="ghost" onclick="toggle('${esc(m.address)}','pause')">멈춤</button>`;
 return `<div class="grid"><div><span class="mod">${esc(m.address)}</span><span class="sub">${esc(m.summary||'')}</span>${pb}</div>`+
  COLS.map(([c,l])=>`<div>${m[c].length?`<span class="colh">${l} ${m[c].length}</span>`+m[c].map(t=>chip(t,n)).join(''):''}</div>`).join('')+'</div>'}).join('')}
function renderMine(rows){document.getElementById('mine').innerHTML=rows.length?rows.map(t=>`<div class="mine"><div>${idl(t.id)}</div>
 <div>${esc(t.title)}${t.progress?`<span class="pg">▶ ${esc(t.progress)}</span>`:''}</div><div><span class="tag">${esc(t.status)}</span>${t.blocked_by.length?' · 막힘':''}</div><div class="sub">${esc(t.result)}</div>
 <div>${['todo','doing','paused'].includes(t.status)?`<button class="ghost" onclick="cancelTicket('${esc(t.id)}')">취소</button>`:''}</div></div>`).join(''):'<p class="sub">보낸 지시가 없어요.</p>'}
async function refresh(){try{const r=await fetch(B+'/api/board',{credentials:'same-origin'});if(!r.ok)throw new Error(r.status);const d=await r.json();
 document.getElementById('layer').textContent=d.layer+' 층';document.getElementById('leader').textContent=d.leader;
 document.getElementById('upd').textContent='갱신 '+ts(d.now);renderCounts(d);renderInbox(d.inbox);renderDoing(d.modules);document.getElementById('board').innerHTML=renderBoard(d.modules);renderMine(d.mine);loadNodes()}
 catch(e){document.getElementById('upd').textContent='연결 끊김 — 다시 시도 중'}}
let pending=null;function soon(){clearTimeout(pending);pending=setTimeout(refresh,300)}
async function live(){let seq=null;const dot=document.getElementById('live');
 for(;;){try{const r=await fetch(B+'/api/events'+(seq===null?'':'?since='+seq),{credentials:'same-origin'});if(!r.ok)throw new Error(r.status);
  const j=await r.json();dot.className='live on';if(seq!==null&&j.events.length)soon();seq=j.seq}
 catch(e){dot.className='live';await new Promise(ok=>setTimeout(ok,5000))}}}
async function answer(id){const c=document.querySelector(`[data-id="${id}"]`),r=c.querySelector('input:checked');
 if(!r){toast('답을 골라 주세요');return}await post('answer',{id,choice:r.value,note:c.querySelector('textarea').value});
 toast(id+' 처리했어요');inboxKey='';refresh()}
async function sendDirective(){const text=document.getElementById('d-text').value.trim();if(!text){toast('지시를 적어 주세요');return}
 const refs=document.getElementById('d-refs').value.split(',').map(s=>s.trim()).filter(Boolean);
 const j=await post('send',{text,refs,priority:document.getElementById('d-pri').value});document.getElementById('d-text').value='';
 document.getElementById('d-refs').value='';toast(j.id+' 보냈어요');refresh()}
async function cancelTicket(id){const reason=prompt(id+'를 취소할까요? 이유:');if(reason===null)return;
 const j=await post('cancel',{id,reason});toast(j.status==='cancelled'?id+' 취소했어요':id+'는 진행 중이라 취소 요청만 남겼어요');refresh()}
async function toggle(addr,act){const reason=prompt(addr+(act==='pause'?' 멈춤':' 재개')+' — 이유(선택):');if(reason===null)return;
 await post(act,{module:addr,reason});toast(addr+(act==='pause'?' 멈췄어요':' 다시 켰어요'));refresh()}
function closeDetail(){document.getElementById('detail').style.display='none';document.body.style.overflow=''}
let NODE=null;const short=(id,top)=>id===top?id:id.split('/').pop()||id;
async function loadNodes(){try{const r=await fetch(B+(NODE?'/api/inner/board?node='+encodeURIComponent(NODE):'/api/nodes'),{credentials:'same-origin'});
 const d=await r.json();if(!r.ok){toast(d.error);NODE=null;return}
 document.getElementById('crumbs').innerHTML=d.crumbs.map((c,i)=>i===d.crumbs.length-1?`<b>${esc(short(c,d.self))}</b>`:
  `<button class="ghost" onclick="goNode(${c===d.self?'null':`'${esc(c)}'`})">${esc(short(c,d.self))}</button>`).join(' › ');
 document.getElementById('nodes').innerHTML=d.children.length?d.children.map(c=>`<button class="ghost node${c.alive?'':' off'}" onclick="goNode('${esc(c.id)}')">${esc(short(c.id))}${c.alive?'':' (멈춤 '+ts(c.alive_at)+')'} ▸</button>`).join(''):'<span class="sub">안쪽 층이 없어요.</span>';
 document.getElementById('inner').innerHTML=NODE?`<p class="sub">${esc(d.layer)} 층 · 갱신 ${ts(d.now)} · 읽기 전용</p>`+
  `<div class="grid head"><div>모듈</div><div>할 일(todo)</div><div>하는 중(doing)</div><div>막힘</div><div>끝남(최근)</div></div>`+renderBoard(d.modules,NODE):''}
 catch(e){}}
function goNode(n){NODE=n;loadNodes()}
async function openTicket(id,node){const r=await fetch(B+(node?'/api/inner/ticket/'+encodeURIComponent(id)+'?node='+encodeURIComponent(node):'/api/ticket/'+encodeURIComponent(id)),{credentials:'same-origin'});const t=await r.json();if(!r.ok){toast(t.error);return}
 const bl=t.blockers.map(b=>`${idl(b.blocker_id,node)} ${b.resolved_at?esc(b.outcome)+' '+ts(b.resolved_at):'<span class="tag warn">기다리는 중</span>'}`).join('<br>');
 document.getElementById('detail-box').innerHTML=`<div class="row close" style="justify-content:space-between;margin:0;background:var(--card)"><h2 style="margin:0">${esc(t.id)} <span class="tag">${esc(t.kind)}</span> <span class="tag">${esc(t.status)}</span></h2>
 <button class="ghost" onclick="closeDetail()">닫기</button></div>
 <h2 class="ttl" style="margin:8px 0 2px;font-size:20px">${esc(t.title)}</h2>
 <div class="sub">${esc(t.from_addr)} → ${esc(t.to_addr)} · ${esc(t.priority)} · trace ${esc(t.trace)} · 만든 때 ${ts(t.created_at)} · 바뀐 때 ${ts(t.updated_at)}</div>
 ${t.progress?`<p style="color:var(--ok)">▶ ${esc(t.progress)} <span class="sub">${ts(t.progress_at)}</span></p>`:''}
 <div class="md">${t.md||''}</div>${t.result?`<h3>결과</h3><div class="md">${t.result_md||''}</div>`:''}
 ${t.data&&Object.keys(t.data).length?`<details><summary class="sub">data(기계용 값)</summary><pre>${esc(JSON.stringify(t.data,null,2))}</pre></details>`:''}
 ${bl?`<h3>블로커</h3><p>${bl}</p>`:''}${t.refs.length?`<h3>참고</h3><p>${t.refs.map(esc).join(', ')}</p>`:''}
 <h3>진행 스레드</h3>${(t.thread||[]).map(x=>`<div class="th ${esc(x.type)}"><span class="who">${esc(x.author)}</span> <span class="tag${x.type==='error'?' bad':''}">${esc(x.type)}</span> <span class="sub">${ts(x.at)}</span><div class="txt">${esc(x.text)}</div></div>`).join('')||'<p class="sub">없음</p>'}
 ${node?`<p class="sub">안쪽 층(${esc(node)}) — 읽기 전용</p>`:`<textarea id="n-text" placeholder="스레드에 남길 글(여러 줄 가능)"></textarea><div class="row"><button onclick="addNote('${esc(t.id)}')">남기기</button></div>`}
 <h3>이력(log)</h3>${t.log.map(l=>`<div class="log"><span class="sub">${ts(l.at)}</span> <b>${esc(l.type)}</b><pre>${esc(JSON.stringify(l.data,null,1))}</pre></div>`).join('')||'<p class="sub">없음</p>'}`;
 document.getElementById('detail').style.display='flex';document.body.style.overflow='hidden'}
async function addNote(id){const text=document.getElementById('n-text').value.trim();if(!text){toast('남길 글을 적어 주세요');return}
 await post('note',{id,text});toast(id+' 스레드에 남겼어요');openTicket(id)}
refresh();live();setInterval(refresh,15000);
</script></body></html>"""
