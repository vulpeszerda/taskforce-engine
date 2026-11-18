"""노드 목록(issue #78) — 이 기계에서 도는 tf 엔진(루트·안쪽 층)이 스스로 올리는 목록. 대시보드·허브가 트리로 본다.

    노드 ID = <인스턴스>:<층 경로>   (예: tftf:/, tftf:/DV, tftf:/DV/Leader)

- 실행기는 모듈을 띄울 때 자기 노드 ID를 TF_NODE로 넘긴다. 그 안에서 뜨는 엔진(연결부든 모듈이 직접 띄우든)은
  TF_NODE를 부모로 삼아 스스로 등록한다. 없으면 루트. 엔진은 자식을 추적하지 않는다 — 자기 항목만 쓴다.
- 파일: ~/.config/taskforce/nodes.toml(TASKFORCE_NODES로 바꿈). 항목 열쇠는 인스턴스 경로(path).
- 엔진은 뜰 때 올리고, 하트비트마다 alive_at만 고치고, 끝날 때 state="stopped". 오래된 항목은 지우지 않는다.
"""
import fcntl
import json
import os
import sys
import time
import tomllib


def path(p=None):
    return p or os.environ.get("TASKFORCE_NODES") or os.path.expanduser("~/.config/taskforce/nodes.toml")


def instance_of(node):
    return (node or "").rpartition(":")[0]


def parent(engine):
    """부모 노드 ID — 실행 환경의 TF_NODE, 없으면 init이 config.toml에 적어 둔 값, 둘 다 없으면 ''(루트)."""
    return os.environ.get("TF_NODE") or engine.cfg.get("parent", "")


def my_instance(engine):
    """이 엔진의 인스턴스 이름 — 티켓 ID 접두어로도 쓴다(tf issue #326)."""
    return engine.cfg.get("instance") or instance_of(parent(engine)) or os.path.basename(engine.project)


def node_id(engine):
    return f"{my_instance(engine)}:{engine.cfg['layer']}"


def load(p=None):
    try:
        with open(path(p), "rb") as f:
            return [n for n in tomllib.load(f).get("nodes", []) if isinstance(n, dict) and n.get("path")]
    except (OSError, tomllib.TOMLDecodeError):
        return []


def _save(rows, p):
    s = json.dumps
    lines = ["# taskforce 노드 목록 — 엔진이 스스로 쓴다(issue #78)"]
    for n in rows:
        lines += ["", "[[nodes]]"] + [f"{k} = {s(n[k], ensure_ascii=False)}" for k in
                                      ("id", "path", "parent", "pid", "cli", "started_at", "alive_at", "beat", "state")
                                      if k in n]
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, p)


def _update(project, fn, p=None):
    """잠금을 잡고 project 항목 하나만 바꾼다(여러 엔진이 같은 파일을 쓴다)."""
    p = path(p)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rows = load(p)
        cur = next((n for n in rows if n["path"] == project), None)
        new = fn(dict(cur) if cur else None)
        rows = [n for n in rows if n["path"] != project] + ([new] if new else [])
        _save(rows, p)


def cli_path():
    """이 엔진을 띄운 `taskforce` 실행 파일의 절대 경로(issue #79) — 다른 프로그램이 그 인스턴스의 tf 버전 그대로
    명령을 부르게. `taskforce run`으로 떴으면 그 파일, 아니면 같은 파이썬 옆의 `taskforce`, 둘 다 없으면 ''."""
    a = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    if os.path.basename(a) == "taskforce" and os.path.isfile(a):
        return a
    b = os.path.join(os.path.dirname(sys.executable), "taskforce")
    return b if os.path.isfile(b) else ""


def _state(engine):
    """running 또는 paused(인스턴스 전체 멈춤, issue #448)."""
    return "paused" if engine.instance_paused() else "running"


def register(engine, beat, p=None):
    now = time.time()
    _update(engine.project, lambda _: {"id": node_id(engine), "path": engine.project, "parent": parent(engine),
                                       "pid": os.getpid(), "cli": cli_path(), "started_at": now, "alive_at": now,
                                       "beat": float(beat), "state": _state(engine)}, p)


def touch(engine, p=None):
    _update(engine.project, lambda n: n and dict(n, alive_at=time.time(), state=_state(engine)), p)


def set_state(engine, p=None):
    """state만 바로 고친다(멈추기·다시 켜기 때) — 꺼진(stopped) 항목은 그대로."""
    _update(engine.project, lambda n: n and (n if n.get("state") == "stopped" else dict(n, state=_state(engine))), p)


def stopped(engine, p=None):
    _update(engine.project, lambda n: n and dict(n, state="stopped", alive_at=time.time()), p)


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False


def alive(n, now=None):
    """지금 도는 노드 — 꺼짐 표시가 없고(인스턴스 멈춤 paused도 엔진은 살아 있다), 마지막 생존이 하트비트 3번 이내이고,
    pid가 살아 있다."""
    now = now or time.time()
    return n.get("state") in ("running", "paused") and now - float(n.get("alive_at", 0)) <= 3 * float(n.get("beat", 30)) \
        and _pid_alive(n.get("pid"))


def listing(all_=False, p=None):
    """노드들(alive 표시 포함). all_이 거짓이면 지금 도는 것만."""
    now = time.time()
    rows = [dict(n, alive=alive(n, now)) for n in load(p)]
    return sorted([n for n in rows if all_ or n["alive"]], key=lambda n: n["id"])


def children(rows, nid):
    return [n for n in rows if n.get("parent") == nid]


def is_below(rows, nid, top):
    """nid가 top의 자손인가 — 부모 사슬을 따라 올라간다(고리가 있어도 멈춘다)."""
    by = {n["id"]: n for n in rows}
    seen = set()
    while nid in by and nid not in seen:
        seen.add(nid)
        nid = by[nid].get("parent", "")
        if nid == top:
            return True
    return False


def tree_lines(rows):
    """트리 글자 그림 — 부모가 목록에 없는 노드가 맨 위."""
    ids = {n["id"] for n in rows}
    out = []

    def walk(n, depth):
        mark = (" (일시 멈춤)" if n.get("state") == "paused" else "") if n.get("alive") else " (멈춤)"
        out.append(f"{'  ' * depth}{n['id']}  pid {n.get('pid')}  {n['path']}{mark}")
        for c in children(rows, n["id"]):
            walk(c, depth + 1)

    for n in rows:
        if n.get("parent", "") not in ids:
            walk(n, 0)
    return out
