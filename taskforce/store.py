"""① 티켓 저장소 — 한 층의 모든 상태(SQLite). DATA.md 2절의 테이블 그대로."""
import contextlib
import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS tickets (
  id TEXT PRIMARY KEY, from_addr TEXT NOT NULL, to_addr TEXT NOT NULL, queue TEXT NOT NULL,
  kind TEXT NOT NULL, priority TEXT NOT NULL, status TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}',
  result TEXT, trace TEXT NOT NULL, deadline REAL,
  run_id TEXT, fail_count INTEGER NOT NULL DEFAULT 0, superseded_by TEXT, mirror_of TEXT,
  wake_once INTEGER NOT NULL DEFAULT 0, deadline_noted INTEGER NOT NULL DEFAULT 0,
  waiting_since_active REAL NOT NULL DEFAULT 0, progress TEXT, progress_at REAL, fyi INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, started_at REAL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tickets_to ON tickets(to_addr, status);
CREATE TABLE IF NOT EXISTS blockers (
  ticket_id TEXT NOT NULL, blocker_id TEXT NOT NULL, resolved_at REAL, outcome TEXT,
  close_on_done INTEGER NOT NULL DEFAULT 0, after INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (ticket_id, blocker_id)
);
CREATE INDEX IF NOT EXISTS ix_blockers_b ON blockers(blocker_id);
CREATE TABLE IF NOT EXISTS refs (ticket_id TEXT NOT NULL, ref_id TEXT NOT NULL, PRIMARY KEY (ticket_id, ref_id));
CREATE INDEX IF NOT EXISTS ix_refs_r ON refs(ref_id);
CREATE TABLE IF NOT EXISTS ticket_attachments (ticket_id TEXT NOT NULL, hash TEXT NOT NULL, name TEXT, PRIMARY KEY (ticket_id, hash));
CREATE TABLE IF NOT EXISTS log (
  ticket_id TEXT NOT NULL, seq INTEGER NOT NULL, at REAL NOT NULL, type TEXT NOT NULL, data TEXT NOT NULL,
  PRIMARY KEY (ticket_id, seq)
);
CREATE TABLE IF NOT EXISTS thread (
  ticket_id TEXT NOT NULL, seq INTEGER NOT NULL, at REAL NOT NULL, author TEXT NOT NULL, type TEXT NOT NULL,
  text TEXT NOT NULL, PRIMARY KEY (ticket_id, seq)
);
CREATE TABLE IF NOT EXISTS thread_attachments (ticket_id TEXT NOT NULL, seq INTEGER NOT NULL, hash TEXT NOT NULL, PRIMARY KEY (ticket_id, seq, hash));
CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY, module TEXT NOT NULL, mode TEXT NOT NULL, token_hash TEXT NOT NULL,
  pid INTEGER, started_at REAL NOT NULL, last_alive_at REAL, ended_at REAL, exit_code INTEGER,
  status TEXT NOT NULL, summary TEXT
);
CREATE TABLE IF NOT EXISTS modules (
  id TEXT PRIMARY KEY, version TEXT, manifest TEXT NOT NULL, root TEXT NOT NULL,
  registered_at REAL NOT NULL, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS timers (module TEXT NOT NULL, name TEXT NOT NULL, every REAL NOT NULL, next_at REAL NOT NULL, cron TEXT, PRIMARY KEY (module, name));
CREATE TABLE IF NOT EXISTS attachments (hash TEXT PRIMARY KEY, size INTEGER, mime TEXT, created_by TEXT, created_at REAL, name TEXT);
"""

TITLE_MAX = 80  # 티켓 제목 최대 길이(issue #105)
TITLE_KEYS = ("title", "summary", "question", "text", "reason", "problem", "action")


def legacy_text(kind, data):
    """옛 형식(data만 있는 티켓)의 title·body(마크다운)를 data에서 채운다(issue #105) — 옛 티켓 옮기기와
    title·body 없이 보낸 옛 호출이 같은 규칙을 쓴다. title = 사람이 읽을 만한 칸의 첫 줄, 없으면 data의 첫 글자 값
    (목록이면 첫 글자 항목 — recall의 query·record의 facts[0], issue #297), 그것도 없으면 kind."""
    d = data if isinstance(data, dict) else {"value": data}
    first = lambda v: next((x for x in (v if isinstance(v, list) else [v]) if isinstance(x, str) and x.strip()), "")
    v = next((s for s in map(first, [d.get(k) for k in TITLE_KEYS] + list(d.values())) if s), "")
    title = " ".join(next(x for x in v.splitlines() if x.strip()).split()) if v else f"{kind} 티켓"
    title = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 1] + "…"
    parts, bullets = [], []
    for k, v in d.items():
        if isinstance(v, str) and "\n" in v.strip():
            parts += ["\n".join(bullets)] if bullets else []
            parts.append(f"**{k}**\n\n{v.strip()}")
            bullets = []
        else:
            v = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
            bullets.append(f"- **{k}**: {v}")
    parts += ["\n".join(bullets)] if bullets else []
    return title, "\n\n".join(parts) or title


class MigrationError(Exception):
    """DB 마이그레이션 실패 또는 엔진보다 새 DB — 엔진을 띄우지 않는다(issue #120)."""


def _columns(db, table):
    return {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}


def _m1_timer_cron(db):
    """timers.cron 칸(issue #2)"""
    if "cron" not in _columns(db, "timers"):
        db.execute("ALTER TABLE timers ADD COLUMN cron TEXT")


def _m2_progress(db):
    """tickets.progress 칸(issue #37)"""
    if "progress" not in _columns(db, "tickets"):
        db.execute("ALTER TABLE tickets ADD COLUMN progress TEXT")
        db.execute("ALTER TABLE tickets ADD COLUMN progress_at REAL")


def _m3_title_body(db):
    """티켓 title·body·data(issue #105)"""
    if "data" in _columns(db, "tickets"):
        return
    # 옛 티켓의 body(JSON)를 data로 옮기고, title·body(마크다운)를 그 data에서 채운다
    db.execute("ALTER TABLE tickets ADD COLUMN title TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE tickets ADD COLUMN data TEXT NOT NULL DEFAULT '{}'")
    for r in db.execute("SELECT id, kind, body FROM tickets").fetchall():
        try:
            data = json.loads(r["body"])
        except ValueError:
            data = {"text": r["body"]}
        title, body = legacy_text(r["kind"], data)
        db.execute("UPDATE tickets SET title=?, body=?, data=? WHERE id=?",
                   (title, body, json.dumps(data, ensure_ascii=False), r["id"]))


def _m4_attachment_name(db):
    """attachments.name 칸 — 올릴 때의 파일 이름(issue #143)"""
    if "name" not in _columns(db, "attachments"):
        db.execute("ALTER TABLE attachments ADD COLUMN name TEXT")


def _m5_fyi(db):
    """tickets.fyi 칸 — 응답이 필요 없는 알림(issue #258)"""
    if "fyi" not in _columns(db, "tickets"):
        db.execute("ALTER TABLE tickets ADD COLUMN fyi INTEGER NOT NULL DEFAULT 0")


def _m6_close_on_done(db):
    """blockers.close_on_done 칸 — 블로커가 done이면 그 결과로 기다리던 티켓을 닫는다(issue #280)"""
    if "close_on_done" not in _columns(db, "blockers"):
        db.execute("ALTER TABLE blockers ADD COLUMN close_on_done INTEGER NOT NULL DEFAULT 0")


def _m7_after(db):
    """blockers.after 칸 — 보낸 쪽이 만들 때 건 순서(tf send --after, issue #281)"""
    if "after" not in _columns(db, "blockers"):
        db.execute("ALTER TABLE blockers ADD COLUMN after INTEGER NOT NULL DEFAULT 0")


# 마이그레이션 — 번호(1부터) 순서대로 한 번씩(issue #120). 새 칸·표는 SCHEMA에도 넣고 여기 끝에 하나 더한다.
# 버전 기록 전에 만든 DB도 이 목록을 처음부터 돈다 — 그래서 저마다 이미 바뀐 DB면 건너뛴다.
MIGRATIONS = (_m1_timer_cron, _m2_progress, _m3_title_body, _m4_attachment_name, _m5_fyi,
              _m6_close_on_done, _m7_after)


class _Rows:
    """잠금 안에서 다 읽어 둔 결과 — 다른 스레드와 커서가 섞이지 않게."""

    def __init__(self, rows):
        self._r = rows

    def fetchone(self):
        return self._r[0] if self._r else None

    def fetchall(self):
        return self._r

    def __iter__(self):
        return iter(self._r)


class _LockedDB:
    """연결 하나를 여러 스레드(API 서버·하트비트·연결부)가 함께 쓰므로 모든 실행을 한 잠금으로 직렬화한다."""

    def __init__(self, conn, lock):
        self.conn = conn
        self.lock = lock

    def execute(self, sql, params=()):
        with self.lock:
            return _Rows(self.conn.execute(sql, params).fetchall())

    def executescript(self, sql):
        with self.lock:
            self.conn.executescript(sql)


class Store:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self._local = threading.local()
        self.db = _LockedDB(conn, self.lock)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.migrated = None  # 이번에 마이그레이션했으면 {"from","to","backup"}
        fresh = not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone()
        self._check_version()
        self.db.executescript(SCHEMA)
        if fresh:  # 새 DB는 SCHEMA가 이미 최신 — 버전만 적는다
            self.db.execute(f"PRAGMA user_version={len(MIGRATIONS)}")
        else:
            self._migrate()

    def version(self):
        return self.db.execute("PRAGMA user_version").fetchone()[0]

    def _check_version(self):
        v = self.version()
        if v > len(MIGRATIONS):  # 새 엔진이 올린 DB를 옛 엔진이 열었다 — 모르는 형식이라 손대지 않는다
            raise MigrationError(f"tickets.db 스키마 버전 {v}이 이 엔진이 아는 버전 {len(MIGRATIONS)}보다 높아요 "
                                 "— 새 tf로 여세요")
        return v

    def _migrate(self):
        """스키마 버전(PRAGMA user_version)보다 높은 번호의 마이그레이션을 순서대로 한 번씩 돌린다(issue #120).
        돌기 전에 backups/에 사본을 뜨고, 전부 한 트랜잭션 안에서 — 중간에 실패하면 하나도 반영되지 않고 MigrationError."""
        v = self._check_version()
        if v >= len(MIGRATIONS):
            return
        d = os.path.join(os.path.dirname(self.path), "backups")
        os.makedirs(d, exist_ok=True)
        dest = os.path.join(d, f"pre-migrate-v{v}-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock())) + ".db")
        self.backup(dest)  # 보존 정리(tickets-*)와 이름이 달라 지워지지 않는다
        n = v + 1
        try:
            with self.tx() as db:
                v = db.execute("PRAGMA user_version").fetchone()[0]  # 같은 DB를 연 다른 프로세스가 먼저 올렸을 수 있다
                for n in range(v + 1, len(MIGRATIONS) + 1):
                    MIGRATIONS[n - 1](db)
                db.execute(f"PRAGMA user_version={len(MIGRATIONS)}")
        except Exception as ex:  # noqa: BLE001 — 무엇이 실패했든 엔진을 띄우지 않는다
            raise MigrationError(f"마이그레이션 {n}번({MIGRATIONS[n - 1].__doc__.strip()})이 실패했어요: {ex} "
                                 f"— DB는 그대로(버전 {v}), 사본 {dest}")
        if v < len(MIGRATIONS):
            self.migrated = {"from": v, "to": len(MIGRATIONS), "backup": dest}

    @contextlib.contextmanager
    def tx(self):
        """모든 변경은 트랜잭션 하나로 — 엔진이 중간에 죽어도 반쯤 바뀐 티켓이 없다(ENGINE 5절).
        같은 스레드에서 겹쳐 열면 바깥 트랜잭션에 합류한다."""
        with self.lock:
            depth = getattr(self._local, "depth", 0)
            if depth:
                self._local.depth = depth + 1
                try:
                    yield self.db
                finally:
                    self._local.depth = depth
                return
            self.db.execute("BEGIN IMMEDIATE")
            self._local.depth = 1
            try:
                yield self.db
            except BaseException:
                self._local.depth = 0
                self.db.execute("ROLLBACK")
                raise
            else:
                self._local.depth = 0
                self.db.execute("COMMIT")

    def backup(self, dest):
        """열린 DB를 일관된 사본으로 뜬다(SQLite 온라인 백업 — 엔진을 멈추지 않는다)."""
        with self.lock:
            out = sqlite3.connect(dest)
            try:
                self.db.conn.backup(out)
            finally:
                out.close()

    # --- meta / counters ---
    def meta_get(self, key, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def meta_set(self, key, value):
        self.db.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))

    def next_id(self, prefix):
        n = self.meta_get(f"seq:{prefix}", 0) + 1
        self.meta_set(f"seq:{prefix}", n)
        return f"{prefix}-{n:06d}"

    def next_ticket_id(self, prefix):
        """티켓 번호(issue #36) — 접두어마다 따로 세고 0을 채우지 않는다(AU-1, AU-2 …).
        옛 티켓(T-000123)의 순번 seq:T와 실행 번호 seq:R과 섞이지 않게 키를 따로 둔다."""
        n = self.meta_get(f"tseq:{prefix}", 0) + 1
        self.meta_set(f"tseq:{prefix}", n)
        return f"{prefix}-{n}"

    def active_seconds(self):
        """엔진 가동 시간 — 에이징·생존 확인의 기준(정지 시간 제외)."""
        return self.meta_get("active_seconds", 0.0)

    # --- reads ---
    def ticket(self, tid):
        r = self.db.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
        return dict(r) if r else None

    def ticket_full(self, tid):
        t = self.ticket(tid)
        if not t:
            return None
        t["data"] = json.loads(t["data"])
        t["blockers"] = [dict(r) for r in self.db.execute(
            "SELECT blocker_id, resolved_at, outcome FROM blockers WHERE ticket_id=? ORDER BY blocker_id", (tid,))]
        t["refs"] = [r["ref_id"] for r in self.db.execute("SELECT ref_id FROM refs WHERE ticket_id=?", (tid,))]
        t["attachments"] = [dict(r) for r in self.db.execute(  # 이름·크기·MIME은 올릴 때 기록(issue #143)
            "SELECT a.hash, COALESCE(a.name, f.name) name, f.size, f.mime FROM ticket_attachments a "
            "LEFT JOIN attachments f ON a.hash IN (f.hash, 'sha256:' || f.hash) WHERE a.ticket_id=? ORDER BY a.rowid",
            (tid,))]
        t["log"] = [dict(r, data=json.loads(r["data"])) for r in self.db.execute(
            "SELECT seq, at, type, data FROM log WHERE ticket_id=? ORDER BY seq", (tid,))]
        t["thread"] = self.thread(tid)
        return t

    def thread(self, tid):
        th = [dict(r) for r in self.db.execute(
            "SELECT seq, at, author, type, text FROM thread WHERE ticket_id=? ORDER BY seq", (tid,))]
        atts = {}  # 글에 붙은 첨부는 그 항목에만 attachments로(issue #292)
        for r in self.db.execute(
                "SELECT a.seq, a.hash, f.name, f.size, f.mime FROM thread_attachments a "
                "LEFT JOIN attachments f ON a.hash IN (f.hash, 'sha256:' || f.hash) WHERE a.ticket_id=? ORDER BY a.rowid",
                (tid,)):
            atts.setdefault(r["seq"], []).append({k: r[k] for k in ("hash", "name", "size", "mime")})
        for x in th:
            if x["seq"] in atts:
                x["attachments"] = atts[x["seq"]]
        return th

    def add_thread(self, tid, author, type_, text, attachments=()):
        """진행 스레드에 항목 하나를 덧붙인다(issue #46). 고치거나 지우는 길은 없다 — 이어 쓰기만."""
        seq = self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM thread WHERE ticket_id=?", (tid,)).fetchone()[0]
        self.db.execute("INSERT INTO thread(ticket_id,seq,at,author,type,text) VALUES(?,?,?,?,?,?)",
                        (tid, seq, self.clock(), author, type_, text))
        for h in attachments:
            self.db.execute("INSERT OR IGNORE INTO thread_attachments(ticket_id,seq,hash) VALUES(?,?,?)", (tid, seq, h))
        return seq

    def open_blockers(self, tid):
        return [r["blocker_id"] for r in self.db.execute(
            "SELECT blocker_id FROM blockers WHERE ticket_id=? AND resolved_at IS NULL", (tid,))]

    def add_log(self, tid, type_, data):
        seq = self.db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM log WHERE ticket_id=?", (tid,)).fetchone()[0]
        self.db.execute("INSERT INTO log(ticket_id,seq,at,type,data) VALUES(?,?,?,?,?)",
                        (tid, seq, self.clock(), type_, json.dumps(data, ensure_ascii=False)))

    def module(self, mid):
        r = self.db.execute("SELECT * FROM modules WHERE id=? AND active=1", (mid,)).fetchone()
        if not r:
            return None
        m = dict(r)
        m["manifest"] = json.loads(m["manifest"])
        return m

    def modules(self):
        out = []
        for r in self.db.execute("SELECT * FROM modules WHERE active=1 ORDER BY id"):
            m = dict(r)
            m["manifest"] = json.loads(m["manifest"])
            out.append(m)
        return out
