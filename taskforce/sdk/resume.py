"""블로커 뒤 다시 깨어난 티켓은 이전 claude 세션을 이어 붙인다(issue #259).

블로커를 걸고 끝난 실행만 세션 기록(session_id·끝난 시각·마지막 컨텍스트 길이·시스템 프롬프트 해시·본 log·스레드 순번)을
남긴다. 같은 티켓이 다시 오면 `--resume`으로 띄우고 바뀐 것(새 log·comments·errors)만 넘긴다.
이어 붙이기는 프롬프트 캐시가 살아 있을 때만 싸서, 아래면 냉시작한다: 기록 없음 · 시간이 지남 · 컨텍스트가 큼
· 시스템 프롬프트가 바뀜 · 세션 파일 없음 · resume 실패.
기록은 사용자 단위 폴더에 홈+티켓마다 한 파일이다(홈을 더럽히지 않게). 엔진 정리(housekeep)가 닫힌 티켓의 것을 지운다.
"""
import glob
import hashlib
import json
import os
import tempfile
import time

RESUME_WINDOW = 55 * 60  # 캐시 수명(1시간)보다 조금 짧게
RESUME_MAX_CONTEXT = 80_000  # 이전 세션 마지막 컨텍스트(토큰)가 이보다 크면 다시 쓰는 값이 냉시작보다 비쌀 수 있다
KEEP = 86400  # 이보다 오래된 기록은 엔진 정리가 티켓 상태와 상관없이 지운다


def sessions_dir():
    return os.environ.get("TASKFORCE_CLAUDE_SESSIONS") or os.path.expanduser("~/.cache/taskforce/claude-sessions")


def _path(home, tid):
    key = hashlib.sha256(f"{os.path.abspath(home)}\n{tid}".encode()).hexdigest()[:24]
    return os.path.join(sessions_dir(), key + ".json")


def prompt_hash(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def load(home, tid):
    try:
        with open(_path(home, tid)) as f:
            r = json.load(f)
        return r if isinstance(r, dict) and isinstance(r.get("session_id"), str) else None
    except (OSError, ValueError):
        return None


def save(home, tid, rec):
    path = _path(home, tid)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".session-")
        with os.fdopen(fd, "w") as f:
            json.dump({**rec, "home": os.path.abspath(home), "ticket": tid}, f)
        os.replace(tmp, path)
    except OSError:
        pass


PROJECTS = os.path.expanduser("~/.claude/projects")  # CLAUDE_CONFIG_DIR은 _env가 지워 늘 기본 위치


def session_files(sid):
    """claude가 남긴 세션 파일 — `<PROJECTS>/<cwd를 바꾼 이름>/<sid>.jsonl`."""
    return glob.glob(os.path.join(glob.escape(PROJECTS), "*", glob.escape(sid) + ".jsonl"))


def drop_session(sid):
    for p in session_files(sid) if sid else []:
        try:
            os.remove(p)
        except OSError:
            pass


def forget(home, tid, keep=None):
    """기록과 그 세션 파일(keep과 같은 id면 파일은 남김)을 지운다."""
    if (rec := load(home, tid)) and rec["session_id"] != keep:
        drop_session(rec["session_id"])
    try:
        os.remove(_path(home, tid))
    except OSError:
        pass


def decide(rec, sp_hash, now=None):
    """이어 붙일 세션 id와 냉시작 이유 → (sid, None) 또는 (None, 이유)."""
    now = time.time() if now is None else now
    if not rec:
        return None, "no_session"
    if now - (rec.get("ended_at") or 0) > RESUME_WINDOW:
        return None, "expired"
    if (rec.get("context_tokens") or 0) > RESUME_MAX_CONTEXT:
        return None, "context_too_long"
    if rec.get("prompt_hash") != sp_hash:
        return None, "prompt_changed"
    if not session_files(rec["session_id"]):
        return None, "no_session_file"
    return rec["session_id"], None


def delta(view, rec):
    """앞 실행 뒤에 바뀐 것만 — 새 log(blocker_resolved 등)·comments·errors. gate는 이번 실행 것이라 그대로."""
    log_seen, thread_seen = rec.get("log_seen") or 0, rec.get("thread_seen") or 0
    out = {"id": view["id"], "log": [x for x in view.get("log") or [] if (x.get("seq") or 0) > log_seen]}
    for k in ("comments", "errors"):
        if new := [x for x in view.get(k) or [] if (x.get("seq") or 0) > thread_seen]:
            out[k] = new
    if view.get("gate"):
        out["gate"] = view["gate"]
    return out


def seen(t):
    """지금 티켓에서 본 마지막 log·스레드 순번."""
    return {"log_seen": max([x.get("seq") or 0 for x in t.get("log") or []], default=0),
            "thread_seen": max([x.get("seq") or 0 for x in t.get("thread") or []], default=0)}


def costs(usage):
    """claude 결과의 비용 — `total_cost_usd`·모델별 `costUSD`는 이어 붙인 세션 전체의 누적값이다(issue #455).
    세션 기록에 남겨 두었다가 다음 실행이 빼서 그 실행 몫만 남긴다."""
    u = usage or {}
    return {"cost_usd": u.get("cost_usd"),
            "model_costs": {m: v.get("cost_usd") for m, v in (u.get("models") or {}).items() if isinstance(v, dict)}}


def increment(usage, rec):
    """이어 붙인 실행의 usage에서 앞 실행까지의 누적 비용(rec의 costs)을 빼 이번 몫만 남긴다(issue #455).
    기록에 값이 없으면(옛 기록) 그대로 둔다. 음수가 되면(누적이 아님) 0이 아니라 그대로 둔다."""
    if not usage:
        return usage
    out = dict(usage)

    def sub(now, before):
        if isinstance(now, (int, float)) and isinstance(before, (int, float)) and now >= before:
            return round(now - before, 6)
        return now
    out["cost_usd"] = sub(usage.get("cost_usd"), rec.get("cost_usd"))
    before = rec.get("model_costs") or {}
    if isinstance(usage.get("models"), dict):
        out["models"] = {m: ({**v, "cost_usd": sub(v.get("cost_usd"), before.get(m))} if isinstance(v, dict) else v)
                         for m, v in usage["models"].items()}
    return out


def blocked(t):
    """블로커를 걸고 끝났나 — todo로 내려갔고 안 풀린 블로커가 있다."""
    return bool(t) and t.get("status") == "todo" and any(not b.get("resolved_at") for b in t.get("blockers") or [])


def prune(homes, is_open, now=None):
    """엔진 정리 — 이 엔진의 모듈 홈 것 중 티켓이 닫혔거나(없거나) KEEP보다 오래된 기록과 세션 파일을 지운다. → 지운 수"""
    now = time.time() if now is None else now
    homes = {os.path.abspath(h) for h in homes if h}
    n = 0
    for p in glob.glob(os.path.join(glob.escape(sessions_dir()), "*.json")):
        try:
            with open(p) as f:
                r = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict) or r.get("home") not in homes:
            continue  # 다른 인스턴스 것은 건드리지 않는다
        if is_open(r.get("ticket")) and now - (r.get("ended_at") or 0) <= KEEP:
            continue
        if isinstance(r.get("session_id"), str):
            drop_session(r["session_id"])
        try:
            os.remove(p)
            n += 1
        except OSError:
            pass
    return n
