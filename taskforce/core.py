"""엔진 핵심 — ③ 검사기 · ④ 전이기 · ⑤ 레지스트리 · ⑦ 하트비트 · ⑧ 첨부 · ⑨ 관찰 기록.

판단하지 않는다(T-0069). 봉투 검사·상태 전이·전달·실행·기록만. 규칙의 근거는 docs/INTERFACE.md(taskforce/1).
행위자(actor) 주소: 모듈은 "/<ID>", 바깥(층 0이면 사람)은 "@outer", 엔진은 "@engine", 정기 일정은 "@timer".
"""
import hashlib
import json
import os
import threading
import time
import tomllib

from . import manifest as mf
from .schema import validate
from .store import Store

PRIORITIES = ("P0", "P1", "P2", "P3")
TERMINAL = ("done", "dropped", "cancelled")
UP_KINDS = ("decision", "report")  # 바깥(사람)이 받는 종류(DATA 5절)

DEFAULT_CONFIG = """# taskforce 층 설정 (OPERATIONS D12 기본값)
layer = "/"
leader = "Leader"
auditor = "AU"
heartbeat = "30s"
aging = "24h"
alive_interval = "60s"
alive_misses = 3
max_concurrency = 4
"""


class TFError(Exception):
    """검사기가 거절한 이유 — 보낸 쪽에 그대로 돌려준다."""


def _now_iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


class Engine:
    def __init__(self, project, clock=time.time):
        self.project = os.path.abspath(project)
        self.dir = os.path.join(self.project, ".taskforce")
        if not os.path.isfile(os.path.join(self.dir, "config.toml")):
            raise TFError(f"초기화되지 않은 프로젝트예요: {self.project} (taskforce init 먼저)")
        with open(os.path.join(self.dir, "config.toml"), "rb") as f:
            c = tomllib.load(f)
        self.cfg = {
            "layer": c.get("layer", "/"),
            "leader": "/" + c.get("leader", "Leader"),
            "auditor": "/" + c.get("auditor", "AU"),
            "heartbeat": mf.parse_duration(c.get("heartbeat", "30s")),
            "aging": mf.parse_duration(c.get("aging", "24h")),
            "alive_interval": mf.parse_duration(c.get("alive_interval", "60s")),
            "alive_misses": int(c.get("alive_misses", 3)),
            "max_concurrency": int(c.get("max_concurrency", 4)),
        }
        self.clock = clock
        self.store = Store(os.path.join(self.dir, "tickets.db"), clock)
        self.lock = threading.RLock()
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self.attach_dir = os.path.join(self.dir, "attachments")
        os.makedirs(self.attach_dir, exist_ok=True)
        self.on_change = None  # 실행기가 깨울 모듈을 알도록(선택)

    @staticmethod
    def init(project, layer="/"):
        d = os.path.join(os.path.abspath(project), ".taskforce")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "config.toml")
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f:
                f.write(DEFAULT_CONFIG.replace('layer = "/"', f'layer = "{layer}"'))
        gi = os.path.join(d, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w") as f:
                f.write("secrets.toml\ntickets.db*\nruns/\nevents.jsonl\nattachments/\napi.sock\n")
        return Engine(project)

    # ------------------------------------------------------------------ 관찰 기록
    def event(self, type_, **fields):
        rec = {"at": _now_iso(self.clock()), "type": type_, **fields}
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with open(self.events_path, "a", encoding="utf-8") as f:
            f.write(line)

    # ------------------------------------------------------------------ 레지스트리
    def register(self, manifest_path):
        m = mf.load(manifest_path)
        with self.lock, self.store.tx() as db:
            db.execute("INSERT INTO modules(id,version,manifest,root,registered_at,active) VALUES(?,?,?,?,?,1) "
                       "ON CONFLICT(id) DO UPDATE SET version=excluded.version, manifest=excluded.manifest, "
                       "root=excluded.root, active=1",
                       (m["id"], m["version"], json.dumps(m, ensure_ascii=False), m["root"], self.clock()))
            db.execute("DELETE FROM timers WHERE module=?", (m["id"],))
            self.store.meta_set(f"paused:{m['id']}", False)
            for t in m["timers"]:
                db.execute("INSERT INTO timers(module,name,every,next_at) VALUES(?,?,?,?)",
                           (m["id"], t["name"], t["every"], self.clock() + t["every"]))
        self.event("module.registered", module=m["id"], version=m["version"])
        return m["id"]

    def deactivate(self, mid):
        with self.lock, self.store.tx() as db:
            db.execute("UPDATE modules SET active=0 WHERE id=?", (mid,))
            db.execute("DELETE FROM timers WHERE module=?", (mid,))
        self.event("module.deactivated", module=mid)

    def home(self, mid):
        """모듈 홈 = 등록한 모듈 디렉터리 자체(INTERFACE 2·6절 — command도 홈 기준). 코드·매니페스트·작업 파일이 한곳에."""
        m = self.store.db.execute("SELECT root FROM modules WHERE id=?", (mid,)).fetchone()
        return m["root"] if m else None

    def refresh(self, mid):
        """깨울 때마다 홈의 module.toml을 다시 읽는다.
        내부(run·timers)는 바로 반영 — 모듈이 자기 실행 방식·내부 구조(중첩 포함)를 스스로 바꿀 수 있다.
        계약(accepts·secrets)은 등록값 유지 — 바꾸려면 다시 등록(사람 승인). 달라졌으면 Leader에 알린다."""
        m = self.store.module(mid)
        snap = m["manifest"]
        try:
            live = mf.load(os.path.join(m["root"], "module.toml"))
        except (OSError, mf.ManifestError) as ex:
            self.incident(mid, f"홈의 module.toml을 읽지 못해 등록된 값으로 실행해요: {ex}")
            return snap
        snap_timers = {t["name"] for t in snap["timers"]}
        live_timers = {t["name"] for t in live["timers"]}
        core = lambda acc, tn: {k: v for k, v in acc.items() if k not in tn}  # noqa: E731
        if (core(live["accepts"], live_timers) != core(snap["accepts"], snap_timers)
                or live["run"]["secrets"] != snap["run"]["secrets"] or live["id"] != snap["id"]):
            sig = json.dumps([live["accepts"], live["run"]["secrets"], live["id"]], sort_keys=True, default=str)
            if self.store.meta_get(f"contract_warned:{mid}") != sig:
                with self.store.tx():
                    self.store.meta_set(f"contract_warned:{mid}", sig)
                self.incident(mid, "홈의 module.toml에서 계약(accepts·secrets·id)이 바뀌었어요 — "
                                   "다시 등록(사람 승인) 전까지 등록된 계약으로 동작해요")
        new = dict(snap)
        new["run"] = dict(live["run"], secrets=snap["run"]["secrets"])
        new["timers"] = live["timers"]
        new["accepts"] = {**core(snap["accepts"], snap_timers), **{t: None for t in live_timers}}
        if new != snap:
            with self.lock, self.store.tx() as db:
                db.execute("UPDATE modules SET manifest=? WHERE id=?", (json.dumps(new, ensure_ascii=False), mid))
                if live_timers != snap_timers or [t["every"] for t in live["timers"]] != [t["every"] for t in snap["timers"]]:
                    db.execute("DELETE FROM timers WHERE module=?", (mid,))
                    for t in live["timers"]:
                        db.execute("INSERT INTO timers(module,name,every,next_at) VALUES(?,?,?,?)",
                                   (mid, t["name"], t["every"], self.clock() + t["every"]))
            self.event("module.refreshed", module=mid, fields=sorted(k for k in new if new[k] != snap.get(k)))
        return new

    def directory(self):
        return [{"address": "/" + m["id"], "version": m["version"], "summary": m["manifest"]["summary"],
                 "accepts": {k: v for k, v in m["manifest"]["accepts"].items()}} for m in self.store.modules()]

    # ------------------------------------------------------------------ 검사 도우미
    def _mod(self, addr):
        if not addr.startswith("/"):
            return None
        return self.store.module(addr[1:])

    def _need_ticket(self, tid):
        t = self.store.ticket(tid)
        if not t:
            raise TFError(f"{tid} 티켓이 없어요")
        return t

    def _owner(self, t):
        return "@outer" if t["to_addr"] in ("@up", "@up:AU") else t["to_addr"]

    def _check_owner(self, actor, t):
        if self._owner(t) != actor:
            raise TFError(f"{t['id']}의 주인({self._owner(t)})만 할 수 있어요")

    def _check_sender_or_leader(self, actor, t):
        if actor not in (t["from_addr"], self.cfg["leader"]) and not (actor == "@outer" and t["from_addr"] == "@outer"):
            raise TFError(f"{t['id']}은 보낸 쪽({t['from_addr']})이나 Leader만 바꿀 수 있어요")

    def _resolve_to(self, actor, to):
        if to == "@self":
            if not actor.startswith("/"):
                raise TFError("@self는 모듈만 쓸 수 있어요")
            return actor
        if to == "@up":
            if actor != self.cfg["leader"]:
                raise TFError("@up은 그 층의 Leader만 보낼 수 있어요")
            return "@up"
        if to == "@up:AU":
            if actor != self.cfg["auditor"]:
                raise TFError("@up:AU는 그 층의 AU만 보낼 수 있어요")
            return "@up:AU"
        if actor == "@outer" and to != self.cfg["leader"]:
            raise TFError("바깥(사람)은 그 층의 Leader에게만 보낼 수 있어요")
        if not self._mod(to):
            raise TFError(f"받는 주소 {to}가 이 층에 없어요")
        return to

    def _check_kind(self, to, kind, body):
        if to in ("@up", "@up:AU"):
            if kind not in UP_KINDS:
                raise TFError(f"바깥으로는 {UP_KINDS}만 보낼 수 있어요")
            return
        m = self._mod(to)
        accepts = m["manifest"]["accepts"]
        if kind not in accepts:
            raise TFError(f"{to}는 {kind!r} 종류를 받지 않아요 (받는 종류: {sorted(accepts)})")
        errs = validate(body, accepts[kind])
        if errs:
            raise TFError("body가 스키마에 맞지 않아요: " + "; ".join(errs))

    # ------------------------------------------------------------------ 보내기
    def send(self, actor, to, kind, body=None, priority=None, blocks=None, refs=None,
             deadline=None, attachments=None, mirror_of=None, run=None, trace=None, _trusted=False):
        body = body if body is not None else {}
        refs = list(refs or [])
        attachments = list(attachments or [])
        with self.lock:
            try:
                if not _trusted:
                    to_addr = self._resolve_to(actor, to)
                    self._check_kind(to_addr, kind, body)
                else:
                    to_addr = to
                if priority is not None and priority not in PRIORITIES:
                    raise TFError(f"priority는 {PRIORITIES} 중 하나예요")
                bt = None
                if blocks:
                    bt = self._need_ticket(blocks)
                    if self._owner(bt) != actor:
                        raise TFError(f"블로커는 내 티켓에만 걸 수 있어요 ({blocks}의 주인은 {self._owner(bt)})")
                    if bt["status"] in TERMINAL:
                        raise TFError(f"{blocks}는 이미 끝났어요")
                for r in refs:
                    self._need_ticket(r)
                for h in attachments:
                    if not os.path.exists(os.path.join(self.attach_dir, h.split(":", 1)[-1])):
                        raise TFError(f"첨부 {h}가 없어요")
            except TFError as e:
                self.event("ticket.rejected", **{"from": actor, "to": to, "kind": kind, "reason": str(e)})
                raise
            now = self.clock()
            with self.store.tx() as db:
                tid = self.store.next_id("T")
                if priority is None:
                    priority = bt["priority"] if bt else "P2"
                queue = "backlog" if actor in ("@timer",) or actor == to_addr else "inbox"
                if trace:
                    pass  # 연결부가 바깥 trace를 그대로 잇는다
                elif bt:
                    trace = bt["trace"]
                elif refs:
                    trace = self.store.ticket(refs[0])["trace"]
                elif run and len(cur := db.execute("SELECT trace FROM tickets WHERE run_id=? AND status='doing'",
                                                   (run,)).fetchall()) == 1:
                    trace = cur[0]["trace"]  # 지금 하고 있는 일에서 나온 티켓은 그 trace를 잇는다
                else:
                    trace = f"{self.cfg['layer']}:{tid}"
                db.execute(
                    "INSERT INTO tickets(id,from_addr,to_addr,queue,kind,priority,status,body,trace,deadline,"
                    "mirror_of,waiting_since_active,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, actor, to_addr, queue, kind, priority, "todo", json.dumps(body, ensure_ascii=False),
                     trace, deadline, mirror_of, self.store.active_seconds(), now, now))
                for r in refs:
                    db.execute("INSERT INTO refs(ticket_id,ref_id) VALUES(?,?)", (tid, r))
                for h in attachments:
                    db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, h))
                if bt:
                    self._add_blocker(db, bt, tid)
            self.event("ticket.created", ticket=tid, **{"from": actor, "to": to_addr}, kind=kind,
                       priority=priority, trace=trace)
            if bt:
                self.event("ticket.changed", ticket=bt["id"], by=actor, fields={"blocker_added": tid})
        self._changed()
        return tid

    def _add_blocker(self, db, t, blocker_id):
        db.execute("INSERT OR IGNORE INTO blockers(ticket_id,blocker_id) VALUES(?,?)", (t["id"], blocker_id))
        if t["status"] == "doing":  # 블로커를 걸면 내려놓는다(INTERFACE 4절)
            db.execute("UPDATE tickets SET status='todo', run_id=NULL, updated_at=? WHERE id=?", (self.clock(), t["id"]))
            self.event("ticket.transition", ticket=t["id"], **{"from": "doing", "to": "todo"}, by="@engine",
                       reason="blocker")

    # ------------------------------------------------------------------ 꺼내기·끝내기
    def take(self, actor, tid, run_id=None):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_owner(actor, t)
            if t["status"] != "todo":
                raise TFError(f"{tid}는 {t['status']} 상태라 꺼낼 수 없어요")
            if self.store.open_blockers(tid) and not t["wake_once"]:
                raise TFError(f"{tid}는 블로커가 남아 있어요: {self.store.open_blockers(tid)}")
            now = self.clock()
            with self.store.tx() as db:
                db.execute("UPDATE tickets SET status='doing', run_id=?, wake_once=0, started_at=COALESCE(started_at,?), "
                           "updated_at=? WHERE id=?", (run_id, now, now, tid))
            self.event("ticket.transition", ticket=tid, **{"from": "todo", "to": "doing"}, by=actor, run=run_id)
        return self.store.ticket_full(tid)

    def done(self, actor, tid, result="", attachments=None):
        return self._finish(actor, tid, "done", result, attachments)

    def drop(self, actor, tid, reason=""):
        return self._finish(actor, tid, "dropped", reason, None)

    def _finish(self, actor, tid, status, result, attachments):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_owner(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 {t['status']}예요")
            if status == "done" and t["status"] != "doing" and actor != "@outer":
                raise TFError(f"{tid}를 먼저 take 해야 done할 수 있어요")
            with self.store.tx() as db:
                for h in attachments or []:
                    db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, h))
                self._close(db, t, status, result, actor)
        self._changed()
        return self.store.ticket_full(tid)

    def _close(self, db, t, status, result, by, superseded_by=None):
        """끝난 티켓 처리 — 기다리던 티켓의 블로커 해소 + 결과 복사, refs 전제 변경 알림(INTERFACE 4·4-2절)."""
        now = self.clock()
        db.execute("UPDATE tickets SET status=?, result=?, run_id=NULL, superseded_by=?, updated_at=? WHERE id=?",
                   (status, result, superseded_by, now, t["id"]))
        self.event("ticket.transition", ticket=t["id"], **{"from": t["status"], "to": status}, by=by)
        atts = [r["hash"] for r in db.execute("SELECT hash FROM ticket_attachments WHERE ticket_id=?", (t["id"],))]
        waiters = [r["ticket_id"] for r in db.execute(
            "SELECT ticket_id FROM blockers WHERE blocker_id=? AND resolved_at IS NULL", (t["id"],))]
        for w in waiters:
            db.execute("UPDATE blockers SET resolved_at=?, outcome=? WHERE ticket_id=? AND blocker_id=?",
                       (now, status, w, t["id"]))
            self.store.add_log(w, "blocker_resolved", {"blocker": t["id"], "outcome": status, "result": result,
                                                       "attachments": atts})
            db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (now, w))
            self.event("blocker.resolved", ticket=w, blocker=t["id"], outcome=status)
        if status in ("dropped", "cancelled"):
            for r in db.execute("SELECT ticket_id FROM refs WHERE ref_id=?", (t["id"],)).fetchall():
                rt = self.store.ticket(r["ticket_id"])
                if rt and rt["status"] not in TERMINAL:
                    self.store.add_log(rt["id"], "premise_changed",
                                       {"ref": t["id"], "change": status, "superseded_by": superseded_by})
                    self.event("ticket.changed", ticket=rt["id"], by="@engine", fields={"premise_changed": t["id"]})

    # ------------------------------------------------------------------ 블로커
    def block(self, actor, tid, blocker):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_owner(actor, t)
            b = self._need_ticket(blocker)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            with self.store.tx() as db:
                if b["status"] in TERMINAL:
                    raise TFError(f"{blocker}는 이미 끝나서 블로커로 걸 수 없어요")
                self._add_blocker(db, t, blocker)
            self.event("ticket.changed", ticket=tid, by=actor, fields={"blocker_added": blocker})
        return self.store.ticket_full(tid)

    def unblock(self, actor, tid, blocker):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_owner(actor, t)
            with self.store.tx() as db:
                db.execute("DELETE FROM blockers WHERE ticket_id=? AND blocker_id=? AND resolved_at IS NULL", (tid, blocker))
            self.event("ticket.changed", ticket=tid, by=actor, fields={"blocker_removed": blocker})
        self._changed()
        return self.store.ticket_full(tid)

    # ------------------------------------------------------------------ 낡은 티켓 (INTERFACE 4-2)
    def amend(self, actor, tid, body=None, priority=None, deadline=None, refs=None):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_sender_or_leader(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            fields = {k: v for k, v in (("body", body), ("priority", priority), ("deadline", deadline), ("refs", refs))
                      if v is not None}
            if priority is not None and priority not in PRIORITIES:
                raise TFError(f"priority는 {PRIORITIES} 중 하나예요")
            if body is not None and t["to_addr"].startswith("/"):
                self._check_kind(t["to_addr"], t["kind"], body)
            with self.store.tx() as db:
                if t["status"] == "doing":
                    self.store.add_log(tid, "change_request", fields)
                else:
                    if body is not None:
                        db.execute("UPDATE tickets SET body=? WHERE id=?", (json.dumps(body, ensure_ascii=False), tid))
                    if priority is not None:
                        db.execute("UPDATE tickets SET priority=? WHERE id=?", (priority, tid))
                    if deadline is not None:
                        db.execute("UPDATE tickets SET deadline=?, deadline_noted=0 WHERE id=?", (deadline, tid))
                    if refs is not None:
                        db.execute("DELETE FROM refs WHERE ticket_id=?", (tid,))
                        for r in refs:
                            db.execute("INSERT INTO refs(ticket_id,ref_id) VALUES(?,?)", (tid, r))
                db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (self.clock(), tid))
            self.event("ticket.changed", ticket=tid, by=actor, fields=sorted(fields))
        return self.store.ticket_full(tid)

    def cancel(self, actor, tid, reason=""):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_sender_or_leader(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            with self.store.tx() as db:
                if t["status"] == "doing":  # 강제로 끊지 않는다 — 주인에게 요청으로
                    self.store.add_log(tid, "cancel_request", {"by": actor, "reason": reason})
                    self.event("ticket.changed", ticket=tid, by=actor, fields={"cancel_request": reason})
                else:
                    self._close(db, t, "cancelled", reason, actor)
        self._changed()
        return self.store.ticket_full(tid)

    def supersede(self, actor, tid, kind=None, body=None, to=None, priority=None):
        with self.lock:
            t = self._need_ticket(tid)
            self._check_sender_or_leader(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            sender = t["from_addr"]
            new = self.send(sender if actor == self.cfg["leader"] and sender.startswith("/") else actor,
                            to or t["to_addr"], kind or t["kind"], body if body is not None else json.loads(t["body"]),
                            priority=priority or t["priority"],
                            refs=[r["ref_id"] for r in self.store.db.execute("SELECT ref_id FROM refs WHERE ticket_id=?", (tid,))])
            with self.store.tx() as db:
                db.execute("UPDATE blockers SET blocker_id=? WHERE blocker_id=? AND resolved_at IS NULL", (new, tid))
                db.execute("UPDATE tickets SET trace=? WHERE id=?", (t["trace"], new))
                self._close(db, t, "cancelled", f"대체: {new}", actor, superseded_by=new)
            self.event("ticket.changed", ticket=tid, by=actor, fields={"superseded_by": new})
        self._changed()
        return new

    # ------------------------------------------------------------------ 읽기
    def get(self, actor, tid):
        t = self.store.ticket_full(tid)
        if not t:
            raise TFError(f"{tid} 티켓이 없어요")
        parties = {t["from_addr"], self._owner(t), self.cfg["leader"]}
        if actor not in parties and actor != "@outer":
            raise TFError(f"{tid}를 볼 수 없어요(보낸 쪽·주인·Leader만)")
        return t

    def queue(self, actor, which="all"):
        q = "SELECT id, from_addr, kind, priority, status, queue, created_at FROM tickets WHERE status IN ('todo','doing')"
        args = []
        if actor == "@outer":
            q += " AND to_addr IN ('@up','@up:AU')"
        else:
            q += " AND to_addr=?"
            args.append(actor)
        if which in ("inbox", "backlog"):
            q += " AND queue=?"
            args.append(which)
        rows = [dict(r) for r in self.store.db.execute(q + " ORDER BY priority, created_at", args)]
        for r in rows:
            r["blocked_by"] = self.store.open_blockers(r["id"])
        return rows

    def next(self, actor):
        """꺼내는 순서(INTERFACE 3-1): 블로커 남은 건 건너뜀 → 우선순위 → 이미 시작한 일 → inbox → backlog → 오래된 것."""
        row = self.store.db.execute(
            "SELECT t.id FROM tickets t WHERE t.to_addr=? AND t.status='todo' AND "
            "(t.wake_once=1 OR NOT EXISTS (SELECT 1 FROM blockers b WHERE b.ticket_id=t.id AND b.resolved_at IS NULL)) "
            "ORDER BY t.priority, (t.started_at IS NULL), (t.queue='backlog'), t.created_at LIMIT 1",
            (actor,)).fetchone()
        return self.store.ticket_full(row["id"]) if row else None

    def has_work(self, mid):
        return self.next("/" + mid) is not None

    # ------------------------------------------------------------------ 첨부 (⑧)
    def attach_put(self, actor, data, name=None, mime=None):
        h = hashlib.sha256(data).hexdigest()
        p = os.path.join(self.attach_dir, h)
        if not os.path.exists(p):
            with open(p + ".tmp", "wb") as f:
                f.write(data)
            os.replace(p + ".tmp", p)
            os.chmod(p, 0o444)
        with self.lock, self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO attachments(hash,size,mime,created_by,created_at) VALUES(?,?,?,?,?)",
                       (h, len(data), mime, actor, self.clock()))
        return "sha256:" + h

    def attach_get(self, actor, ref):
        h = ref.split(":", 1)[-1]
        ok = actor in ("@outer", self.cfg["leader"])
        if not ok:
            ok = self.store.db.execute(
                "SELECT 1 FROM ticket_attachments a JOIN tickets t ON t.id=a.ticket_id "
                "WHERE a.hash IN (?,?) AND (t.from_addr=? OR t.to_addr=?) LIMIT 1", (h, ref, actor, actor)).fetchone()
        if not ok:
            ok = self.store.db.execute(
                "SELECT 1 FROM log l JOIN tickets t ON t.id=l.ticket_id WHERE t.to_addr=? AND l.data LIKE ? LIMIT 1",
                (actor, f"%{h}%")).fetchone()
        if not ok:
            raise TFError("이 첨부를 볼 수 없어요(실린 티켓의 양쪽과 결과를 받은 쪽만)")
        with open(os.path.join(self.attach_dir, h), "rb") as f:
            return f.read()

    # ------------------------------------------------------------------ 엔진이 보내는 티켓
    def engine_send(self, sender, to, kind, body):
        return self.send(sender, to, kind, body, _trusted=True)

    def incident(self, module, reason, run=None, ticket=None):
        self.event("incident", module=module, run=run, reason=reason)
        if self._mod(self.cfg["leader"]):
            self.engine_send("@engine", self.cfg["leader"], "incident",
                             {"module": module, "reason": reason, "run": run, "ticket": ticket})

    # ------------------------------------------------------------------ ⑦ 하트비트의 시간 사건
    def tick_time(self, elapsed):
        """1. timer · 2. 기한·에이징 — 시간이 지나서 생기는 일만(ENGINE 3절). 생존·디스패치는 실행기가."""
        now = self.clock()
        with self.lock:
            with self.store.tx():
                self.store.meta_set("active_seconds", self.store.active_seconds() + elapsed)
            active = self.store.active_seconds()
            for tm in self.store.db.execute("SELECT * FROM timers WHERE next_at<=?", (now,)).fetchall():
                with self.store.tx() as db:
                    db.execute("UPDATE timers SET next_at=? WHERE module=? AND name=?",
                               (now + tm["every"], tm["module"], tm["name"]))
                self.engine_send("@timer", "/" + tm["module"], tm["name"], {"scheduled_at": _now_iso(now)})
                self.event("timer.fired", module=tm["module"], name=tm["name"])
            with self.store.tx() as db:
                for t in db.execute("SELECT * FROM tickets WHERE deadline IS NOT NULL AND deadline<=? AND deadline_noted=0 "
                                    "AND status NOT IN ('done','dropped','cancelled')", (now,)).fetchall():
                    db.execute("UPDATE tickets SET deadline_noted=1 WHERE id=?", (t["id"],))
                    self.store.add_log(t["id"], "deadline_passed", {"ticket": t["id"]})
                    for w in db.execute("SELECT ticket_id FROM blockers WHERE blocker_id=? AND resolved_at IS NULL",
                                        (t["id"],)).fetchall():
                        self.store.add_log(w["ticket_id"], "deadline_passed", {"ticket": t["id"]})
                        db.execute("UPDATE tickets SET wake_once=1 WHERE id=?", (w["ticket_id"],))
                    self.event("deadline.passed", ticket=t["id"])
                for t in db.execute("SELECT id, priority FROM tickets WHERE status='todo' AND priority IN ('P2','P3') "
                                    "AND ? - waiting_since_active >= ?", (active, self.cfg["aging"])).fetchall():
                    newp = {"P3": "P2", "P2": "P1"}[t["priority"]]
                    db.execute("UPDATE tickets SET priority=?, waiting_since_active=? WHERE id=?", (newp, active, t["id"]))
                    self.event("ticket.changed", ticket=t["id"], by="@engine", fields={"aging": newp})
        self._changed()

    def _changed(self):
        if self.on_change:
            self.on_change()
