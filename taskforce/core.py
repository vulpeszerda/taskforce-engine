"""엔진 핵심 — ③ 검사기 · ④ 전이기 · ⑤ 레지스트리 · ⑦ 하트비트 · ⑧ 첨부 · ⑨ 관찰 기록.

판단하지 않는다(T-0069). 봉투 검사·상태 전이·전달·실행·기록만. 규칙의 근거는 docs/INTERFACE.md(taskforce/1).
행위자(actor) 주소: 모듈은 "/<ID>", 바깥(층 0이면 사람)은 "@outer", 엔진은 "@engine", 정기 일정은 "@timer".
"""
import datetime
import fcntl
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
from collections import deque
import tomllib

from . import cron
from . import hooks as hooks_mod
from . import manifest as mf
from . import nodes
from .schema import unsupported, validate
from .sdk import resume as sessions
from . import upgrade as upgrade_mod
from . import vcs
from .store import TITLE_MAX, MigrationError, Store, legacy_text
from .writing import DEFAULT_RULES

PRIORITIES = ("P0", "P1", "P2", "P3")
TERMINAL = ("done", "dropped", "cancelled")
SHOWN_NOTE = "요청 쪽 note를 주인에게 보여 줌"  # 이 system note 앞의 요청 쪽 note는 본 것으로 친다(issue #302)
PROGRESS_MAX = 200  # progress 한 줄 최대 길이(issue #37)
NOTE_MAX = 4000  # 진행 스레드 항목 하나의 최대 길이(issue #46)
SIMILAR_WINDOW = 1800  # tf send 겹침 경고: 이만큼(초) 안에 끝난 티켓도 본다(issue #174)
# 엔진 사건 경보(issue #341): 이 창(초) 안에서 기준을 넘으면 /LN에 signal을 한 번 보낸다
ALARM_WINDOW = 900
ALARM_INCIDENTS = 5  # 같은 (module, reason) incident
ALARM_DROPPED = 10  # 포기 처리(dropped)
ALARM_RUNS = 20  # 실패율을 볼 최소 실행 수 — 실패가 절반을 넘으면
ERROR_MAX = 2000  # 실행 실패 때 스레드에 싣는 에러 메시지 최대 길이
LOG_MAX = 200_000  # 실행 로그 열람(run_logs) 때 stdout·stderr를 끝에서 이만큼(바이트)까지
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "cost_usd",
              "turns")  # 흐름 지표가 합하는 실행 요약 usage 칸(issue #195)
UP_KINDS = ("decision", "report", "relay")  # 바깥(사람)이 받는 종류(DATA 5절)
# relay = 다른 인스턴스에 그대로 넘겨 달라는 중계 부탁(issue #504). 코어 팩 Leader schemas/relay.json과 같다.
RELAY_SCHEMA = {"type": "object", "required": ["instance", "text"],
                "properties": {"instance": {"type": "string", "minLength": 1}, "text": {"type": "string", "minLength": 1},
                               "kind": {"type": "string", "minLength": 1}}}
AWAIT_ADDR = "@await"  # tf await의 명령을 돌리는 엔진 내장 스크립트 워커(issue #330)
AWAIT_TIMEOUT = "30m"  # tf await 제한 시간 기본값
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_TF_IN_SCRIPT = re.compile(r"(?:^|[\s;&|(`/])tf(?:\s|$)")


def _calls_tf(command):
    """tf await 명령이 tf를 부르나 — 첫 토큰이 tf이거나, 셸(sh -c …)에 준 글 안에 tf 호출이 있으면(issue #374).
    await 명령엔 토큰이 없어 tf가 늘 거절되니, 폴링 루프가 제한 시간을 다 쓰기 전에 맡길 때 막는다."""
    first = os.path.basename(command[0])
    if first == "tf":
        return True
    return first in _SHELLS and any(_TF_IN_SCRIPT.search(x) for x in command[1:])
UPGRADE_CRON = "*/5 * * * *"  # 자동 업그레이드 기본 주기 — 5분(확인은 git ls-remote 한 번, issue #122·#130)
VCS_EVERY = 300  # 실행과 무관한 설정 변경(사람 손)을 인스턴스 레포에 담는 주기(issue #403)
ISSUE_IN_TITLE = re.compile(r"issue #(\d+)")


def _issue_numbers(data, title):
    """티켓이 다루는 tf issue 번호 — data.issue와 title의 `issue #N`(issue #306). body의 번호는 배경 언급이 많아 보지 않는다."""
    nums = {int(n) for n in ISSUE_IN_TITLE.findall(title or "")}
    issue = data.get("issue") if isinstance(data, dict) else None
    if isinstance(issue, int) or (isinstance(issue, str) and issue.lstrip("#").isdigit()):
        nums.add(int(str(issue).lstrip("#")))
    return nums


DEFAULT_CONFIG = """# taskforce 층 설정 (OPERATIONS D12 기본값)
layer = "/"
leader = "Leader"
auditor = "AU"
registrar = "DV"
architect = "AR"
librarian = "ST"
heartbeat = "30s"
aging = "24h"
fyi_wait = "6h"           # 알림 티켓(--fyi)만 쌓였을 때 가장 오래된 것이 이만큼 기다리면 한 번 깨운다(issue #258)
alive_interval = "60s"
alive_misses = 3
max_concurrency = 20      # 층 전체 실행 안전 상한(tf await 명령은 같은 값으로 따로 셈, issue #462) — Claude 세션 상한(기기 전체 10)은 따로(issue #247)
tempfail_backoff_max = "30m"  # 환경 실패(종료 코드 75)로 쉬는 시간의 최대 — 1분부터 두 배씩(issue #48)
events_keep = "90d"       # 관찰 기록 보존
attach_keep = "30d"       # 닫힌 티켓의 첨부 보존(참조가 남아 있으면 유지)
backup_every = "1d"       # tickets.db 사본 주기
backup_keep = 7           # 남길 사본 수

# 첨부 공유(issue #102) — 파일 경로를 마지막 인자로 받아 공유 링크를 stdout 첫 줄에 내는 명령. 사람만 바꾼다.
# 있으면 `tf share <파일>`이 첨부하고 링크를 돌려준다(없으면 첨부만 하고 링크는 없다).
# share = ["share-file"]

# 자동 업그레이드(issue #122) — 이 주기로 새 tf를 확인해 올리고, 새 버전이 안 뜨면 되돌린다. 없으면 5분마다.
# [upgrade]
# cron = "*/5 * * * *"

# tf await 그룹별 동시 실행 수(issue #330) — 같은 그룹은 이 층의 모든 모듈이 함께 센다. 없는 그룹은 1.
# [await.groups]
# gradle = 2
# emulator = 1

# 훅 — 관찰 기록 사건을 바깥 프로그램에 전달(docs/ENGINE.md 5-1절). 사람만 바꾼다.
# [[hooks]]
# on = ["ticket.created", "ticket.transition", "ticket.progress"]   # "*"이면 엔진의 모든 사건
# command = ["./hooks/notify.sh"]      # 또는 url = "http://127.0.0.1:8787/hook"
"""

# init 프로필별 역할 줄(issue #331) — DEFAULT_CONFIG의 full 줄을 worker 줄로 바꿔 쓴다
PROFILES = {
    "full": 'leader = "Leader"\nauditor = "AU"\nregistrar = "DV"\narchitect = "AR"\nlibrarian = "ST"\n',
    "worker": ('# 프로필 worker(issue #331) — 역할이 비었다: 권한은 바깥(@outer)만, 엔진 알림은 보내지 않는다.\n'
               '# LLM 모듈을 더하면 그 ID를 적는다(예: leader = "Leader").\n'
               'leader = ""\nauditor = ""\nregistrar = ""\narchitect = ""\nlibrarian = ""\n'),
}
assert PROFILES["full"] in DEFAULT_CONFIG


class TFError(Exception):
    """검사기가 거절한 이유 — 보낸 쪽에 그대로 돌려준다."""


def _now_iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ts))


def _iso_ts(at, name="시각"):
    """ISO 시각 → timestamp(issue #202). 시간대가 없으면 로컬 시각으로 본다. 잘못된 형식은 거절한다."""
    try:
        return datetime.datetime.fromisoformat(at).astimezone().timestamp()
    except (TypeError, ValueError):
        raise TFError(f"{name}은 ISO 시각이어야 해요(예: 2026-10-30T13:09:00Z): {at!r}") from None


def _ev_ts(ev):
    """사건의 at → timestamp. at이 없거나 깨졌으면 가장 이른 시각으로 본다(기간 시작에 걸러진다)."""
    try:
        return datetime.datetime.fromisoformat(ev.get("at", "")).astimezone().timestamp()
    except (TypeError, ValueError):
        return float("-inf")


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
            "instance": c.get("instance", ""),  # 노드 ID의 앞부분(issue #78) — 없으면 부모의 것, 그것도 없으면 폴더 이름
            "parent": c.get("parent", ""),      # init 때 TF_NODE가 있었으면 그 값(부모 노드 ID)
            # 역할 = 권한을 가진 주소. ""이면 그 역할이 비었다 — 권한은 @outer만, 알림은 보내지 않는다(issue #331)
            **{k: ("/" + c.get(k, d) if c.get(k, d) else None)
               for k, d in (("leader", "Leader"), ("auditor", "AU"), ("registrar", "DV"), ("architect", "AR"),
                            ("librarian", "ST"))},
            "heartbeat": mf.parse_duration(c.get("heartbeat", "30s")),
            "aging": mf.parse_duration(c.get("aging", "24h")),
            "fyi_wait": mf.parse_duration(c.get("fyi_wait", "6h")),  # issue #258
            # @peer:<이름>으로 지시를 바로 넘길 수 있는 같은 기계의 다른 인스턴스(issue #505) — 비면 꺼짐
            "peers": [str(x) for x in c.get("peers", []) if str(x)],
            "alive_interval": mf.parse_duration(c.get("alive_interval", "60s")),
            "alive_misses": int(c.get("alive_misses", 3)),
            "max_concurrency": int(c.get("max_concurrency", 20)),
            "tempfail_backoff_max": mf.parse_duration(c.get("tempfail_backoff_max", "30m")),
            "events_keep": mf.parse_duration(c.get("events_keep", "90d")),
            "attach_keep": mf.parse_duration(c.get("attach_keep", "30d")),
            "backup_every": mf.parse_duration(c.get("backup_every", "1d")),
            "backup_keep": int(c.get("backup_keep", 7)),
            "share": c.get("share") or None,  # issue #102
            "upgrade_cron": (c.get("upgrade") or {}).get("cron", UPGRADE_CRON),  # issue #122
            "await_groups": (c.get("await") or {}).get("groups") or {},  # issue #330
        }
        g = self.cfg["await_groups"]
        if not (isinstance(g, dict) and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in g.values())):
            raise TFError("config.toml [await.groups]는 그룹 이름 = 1 이상의 정수여야 해요")
        if self.cfg["share"] is not None and not (isinstance(self.cfg["share"], list) and
                                                  all(isinstance(x, str) and x for x in self.cfg["share"])):
            raise TFError("config.toml share는 문자열 목록(명령과 인자)이어야 해요")
        try:
            cron.parse(self.cfg["upgrade_cron"])
        except cron.CronError as ex:
            raise TFError(f"config.toml [upgrade] cron이 잘못됐어요: {ex}")
        self.clock = clock
        self.auto_upgrade = False  # 주기 확인은 엔진을 띄운 `taskforce run`만 켠다(issue #122)
        self._upgrading = None
        self.lock = threading.RLock()
        self.events_path = os.path.join(self.dir, "events.jsonl")
        self.attach_dir = os.path.join(self.dir, "attachments")
        self.backup_dir = os.path.join(self.dir, "backups")
        os.makedirs(self.attach_dir, exist_ok=True)
        self._ev_lock = threading.Lock()  # 관찰 기록 추가와 보존 정리(파일 다시 쓰기)가 겹치지 않게
        self._ev_cond = threading.Condition()  # 새 사건이 생기면 기다리던 구독(subscribe)을 깨운다
        self._alarm_seen = {}  # 경보 기준별 창 안 사건 (시각, 티켓, 실패 여부)(issue #341)
        self._alarm_on = set()  # 지금 기준을 넘어 이미 알린 기준 — 벗어나면 빠진다
        self._vcs_lock = threading.Lock()  # 설정 영역 커밋이 겹치지 않게(issue #403)
        self._vcs_at = 0
        self._vcs_warned = set()  # 한 번 알린 것(레포 없음·자기 .git이 있는 홈)
        self._run_tickets = {}  # 실행 ID → 그 실행이 꺼낸 "티켓 종류" — 커밋 메시지에 싣는다
        self.on_change = None  # 실행기가 깨울 모듈을 알도록(선택)
        self.hooks = None
        try:
            self.store = Store(os.path.join(self.dir, "tickets.db"), clock)
        except MigrationError as ex:  # 엔진을 띄우지 않는다 — 무엇이 실패했는지 관찰 기록에 남긴다(issue #120)
            self.event("engine.migration_failed", reason=str(ex))
            raise TFError(f"tickets.db를 열지 못했어요: {ex}")
        if self.store.migrated:
            self.event("engine.migrated", **self.store.migrated)
        try:
            specs = hooks_mod.parse(c.get("hooks"))
        except ValueError as e:
            raise TFError(f"config.toml 훅 설정이 잘못됐어요: {e}")
        self.hooks = hooks_mod.Hooks(specs, self.project, self._hook_failed, self._hook_paused,
                                     self._hook_resumed) if specs else None

    @staticmethod
    def init(project, layer="/", instance=None, parent=None, rules=False, profile=None):
        """층을 만든다. 실행 환경에 TF_NODE(부모 노드 ID)가 있으면 부모로 기록하고 인스턴스 이름을 물려받는다(issue #78).
        rules=True면(`taskforce init`) 층 규칙 틀 rules.md도 없을 때 만든다(issue #106). 안쪽 층(bridge)은 바깥 규칙을 이어받으므로 만들지 않는다.
        profile(issue #331): full = 역할 셋(Leader·AU·DV)을 둔다 · worker = 역할을 모두 비운다(스크립트 모듈만 도는 층).
        없으면 부모가 없는 층은 full, 부모가 있는 층(TF_NODE)은 worker. 이미 있는 config.toml은 건드리지 않는다."""
        if profile not in (None, *PROFILES):
            raise TFError(f"프로필은 {' · '.join(PROFILES)} 중 하나예요: {profile}")
        d = os.path.join(os.path.abspath(project), ".taskforce")
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "config.toml")
        if not os.path.exists(p):
            parent = os.environ.get("TF_NODE", "") if parent is None else parent
            instance = instance or parent.rpartition(":")[0] or os.path.basename(os.path.abspath(project))
            head = f'layer = "{layer}"\ninstance = {json.dumps(instance, ensure_ascii=False)}' + \
                (f"\nparent = {json.dumps(parent, ensure_ascii=False)}" if parent else "")
            text = DEFAULT_CONFIG.replace('layer = "/"', head)
            if (profile or ("worker" if parent else "full")) == "worker":
                text = text.replace(PROFILES["full"], PROFILES["worker"])
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        gi = os.path.join(d, ".gitignore")
        if not os.path.exists(gi):
            with open(gi, "w") as f:
                f.write("secrets.toml\ntickets.db*\nruns/\nevents.jsonl\nattachments/\nshared/\nbackups/\nhomes/\napi.sock\nrules.inherited.md\ngoals.inherited.md\n")
        rp = os.path.join(d, "rules.md")
        if rules and not os.path.exists(rp):
            with open(rp, "w", encoding="utf-8") as f:
                f.write(DEFAULT_RULES)
        return Engine(project)

    # ------------------------------------------------------------------ 관찰 기록
    def event(self, type_, **fields):
        """관찰 기록 한 줄. 사건마다 층 안에서 1씩 늘어나는 순번 seq를 단다(issue #45) — 끊겼다 다시 붙는
        구독(watch·subscribe)이 어디까지 받았는지 이 번호로 이어 간다. 순번은 파일 끝 줄에서 읽으므로
        같은 층을 여는 다른 프로세스(taskforce pause 등)와도 파일 잠금으로 겹치지 않는다."""
        with self._ev_lock:
            f = self._open_events()
            try:
                seq, newline = self._tail_seq(f)
                rec = {"seq": seq + 1, "at": _now_iso(self.clock()), "type": type_, **fields}
                f.write((("" if newline else "\n") + json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
                f.flush()
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
                f.close()
        with self._ev_cond:
            self._ev_cond.notify_all()
        self._alarm_note(type_, fields)
        if self.hooks and self.hooks.wants(type_):
            # 지금 스레드에서 읽어야 아직 커밋 전인 같은 트랜잭션의 변경까지 보인다.
            self._summarize(rec)
            self.hooks.dispatch(rec)

    def _open_events(self):
        """events.jsonl을 덧붙이기로 열고 잠근다. 잠그는 사이 보존 정리가 파일을 바꿔 끼웠으면 새 파일로 다시 연다."""
        while True:
            f = open(self.events_path, "a+b")
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                if os.fstat(f.fileno()).st_ino == os.stat(self.events_path).st_ino:
                    return f
            except FileNotFoundError:
                pass
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()

    @staticmethod
    def _tail_seq(f):
        """(마지막 사건의 seq, 파일이 줄바꿈으로 끝나는지). 순번이 생기기 전의 기록만 있으면 0."""
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        if pos == 0:
            return 0, True
        f.seek(pos - 1)
        newline = f.read(1) == b"\n"
        buf = b""
        while pos > 0:
            n = min(65536, pos)
            pos -= n
            f.seek(pos)
            buf = f.read(n) + buf
            lines = buf.split(b"\n")
            buf = lines[0] if pos > 0 else b""
            for line in reversed(lines[1:] if pos > 0 else lines):
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue  # 빈 줄·쓰다 만 줄
                return (ev.get("seq") or 0) if isinstance(ev, dict) else 0, newline
        return 0, newline

    def last_seq(self):
        if not os.path.exists(self.events_path):
            return 0
        with open(self.events_path, "rb") as f:
            return self._tail_seq(f)[0]

    def events_after(self, since_seq):
        """seq가 since_seq보다 큰 사건(오래된 순). 파일 끝에서부터 거꾸로 읽어 since_seq에 닿으면 멈춘다 —
        실시간 구독이 매번 파일 전체를 읽지 않게."""
        if not os.path.exists(self.events_path):
            return []
        out = []
        with open(self.events_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            pos, buf = f.tell(), b""
            while pos > 0:
                n = min(65536, pos)
                pos -= n
                f.seek(pos)
                buf = f.read(n) + buf
                lines = buf.split(b"\n")
                buf = lines[0] if pos > 0 else b""
                for line in reversed(lines[1:] if pos > 0 else lines):
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict) or not isinstance(ev.get("seq"), int) or ev["seq"] <= since_seq:
                        out.reverse()
                        return out
                    out.append(ev)
        out.reverse()
        return out

    def subscribe(self, actor, since_seq=None, on=None, timeout=20.0, limit=500):
        """실시간 구독(issue #45) — 관찰 기록과 같은 권한(Leader·AU·사람). seq가 since_seq보다 큰 사건 중 on(type 앞부분
        목록, "*"는 전부)에 맞는 것을 돌려준다. 없으면 생길 때까지 최대 timeout초 기다린다(롱 폴링).
        돌려주는 seq까지 받은 것이니 다음에는 since_seq=seq로 부르면 빠짐없이 이어진다.
        since_seq를 주지 않으면 지금 위치만 돌려준다(지금부터 받기)."""
        if actor not in (self.cfg["leader"], self.cfg["auditor"], "@outer"):
            raise TFError("구독은 그 층의 Leader·AU만 할 수 있어요")
        if isinstance(on, str):
            on = [on]
        on = [p for p in (on or []) if p] or ["*"]
        if since_seq is None:
            return {"events": [], "seq": self.last_seq()}
        cur, limit = int(since_seq), max(1, int(limit))
        end = time.monotonic() + max(0.0, min(float(timeout), 30.0))
        while True:
            got = []
            for ev in self.events_after(cur):
                if hooks_mod.match(on, ev.get("type", "")):
                    got.append(ev)
                cur = ev["seq"]
                if len(got) >= limit:
                    break
            left = end - time.monotonic()
            if got or left <= 0:
                return {"events": got, "seq": cur}
            with self._ev_cond:  # 같은 프로세스의 새 사건이면 곧바로 깨고, 다른 프로세스가 쓴 것은 1초마다 다시 본다
                self._ev_cond.wait(timeout=min(left, 1.0))

    def _summarize(self, rec):
        """훅에 싣는 대상 요약(issue #38·#45). body·result·note 같은 내용은 싣지 않는다(DATA 3절)."""
        if isinstance(rec.get("ticket"), str) and (t := self.store.ticket(rec["ticket"])):
            rec["ticket_info"] = {"id": t["id"], "from": t["from_addr"], "to": t["to_addr"], "kind": t["kind"],
                                  "status": t["status"], "progress": t["progress"], "priority": t["priority"]}
        if isinstance(rec.get("run"), str) and (r := self.store.db.execute(
                "SELECT * FROM runs WHERE id=?", (rec["run"],)).fetchone()):
            try:
                s = json.loads(r["summary"]) if r["summary"] else None
            except ValueError:
                s = None
            s = s if isinstance(s, dict) else {}
            rec["run_info"] = {"id": r["id"], "module": r["module"], "mode": r["mode"], "status": r["status"],
                               "exit_code": r["exit_code"], "started_at": _now_iso(r["started_at"]),
                               "ended_at": _now_iso(r["ended_at"]) if r["ended_at"] else None,
                               "handled": s.get("handled"), "usage": s.get("usage")}
        if isinstance(rec.get("module"), str) and (m := self.store.db.execute(
                "SELECT id, version, manifest, active FROM modules WHERE id=?", (rec["module"],)).fetchone()):
            p = self.paused(m["id"])
            rec["module_info"] = {"id": m["id"], "version": m["version"], "active": bool(m["active"]),
                                  "mode": json.loads(m["manifest"])["run"]["mode"], "paused": bool(p),
                                  "paused_by": p and p["by"], "paused_reason": p and p["reason"]}
        if rec["type"].startswith("engine."):
            rec["engine_info"] = {"layer": self.cfg["layer"], "restart_pending": self.restart_request()}

    def _hook_failed(self, hook, ev, reason):
        self.event("hook.failed", hook=hook["index"], event_type=ev.get("type"), ticket=ev.get("ticket"),
                   reason=reason)

    def _hook_paused(self, hook, failures, seconds):
        self.event("hook.paused", hook=hook["index"], failures=failures, seconds=seconds,
                   reason=f"연속 {failures}회 실패 — {seconds:g}초 쉬고 다시 보내요(쉬는 동안의 사건은 건너뜀)")

    def _hook_resumed(self, hook, skipped):
        self.event("hook.resumed", hook=hook["index"], skipped=skipped)

    # ------------------------------------------------------------------ 규칙 체계 (issue #21·#54)
    # 위에서부터 겹쳐 쌓는다(위가 우선, 아래는 더 엄격하게만): 이어받은 규칙 → 이 층 규칙 → 모듈 R&R(등록본)
    # → 모듈 규칙 → 모듈 목표. 엔진은 쌓아서 전달만 한다 — 지켰는지·부딪히는지 판단하지 않는다(충돌은 AU가 감사에서).
    CHARTER, MOD_RULES, GOALS = "CHARTER.md", "RULES.md", "GOALS.md"
    INHERITED_RULES, INHERITED_GOALS = "rules.inherited.md", "goals.inherited.md"

    @staticmethod
    def _read(path):
        if not path or not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read().strip()

    @staticmethod
    def _hash(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else None

    @staticmethod
    def _first_line(text):
        for line in (text or "").splitlines():
            if line.strip():
                return line.strip()[:200]
        return ""

    def rules(self, actor=None):
        """actor 기준으로 쌓은 규칙. 모듈이 아니면(사람·엔진) 층의 규칙(이어받은 것 + rules.md)만.
        items: [{priority(1이 가장 우선), kind, source, editable, text}] · text: 쌓은 전문 ·
        inheritable: 안쪽 층에 이어 줄 몫(목표 뺀 전부) · goals: 이 모듈의 목표(안쪽 Leader의 기본 목표가 됨)."""
        inherited = self._read(os.path.join(self.dir, self.INHERITED_RULES))
        local = self._read(os.path.join(self.dir, "rules.md"))
        items = []
        if inherited:
            items.append({"kind": "inherited", "source": "바깥 층에서 이어받은 규칙 (이 층에서 바꿀 수 없음)",
                          "editable": False, "text": inherited})
        if local:
            items.append({"kind": "layer", "source": "이 층의 규칙 (rules.md — 이 층의 바깥이 정함)",
                          "editable": False, "text": local})
        m = self.store.module(actor[1:]) if actor and actor.startswith("/") else None
        goals = ""
        if m:
            mid, root = m["id"], m["root"]
            charter = (self.store.meta_get(f"charter:{mid}") or {}).get("text", "")
            if charter:
                items.append({"kind": "charter", "editable": False, "text": charter,
                              "source": f"/{mid}의 R&R (CHARTER.md 등록본 — 모듈이 못 고침, 바꾸려면 Leader에 decision)"})
            own = self._read(os.path.join(root, self.MOD_RULES))
            if own:
                items.append({"kind": "rules", "editable": True, "text": own,
                              "source": f"/{mid}의 규칙 (RULES.md — 모듈이 직접 고침)"})
            goals, src = self._read(os.path.join(root, self.GOALS)), "GOALS.md"
            if not goals and actor == self.cfg["leader"]:
                goals, src = self._read(os.path.join(self.dir, self.INHERITED_GOALS)), "바깥 모듈이 넘겨준 기본값"
            if goals:
                items.append({"kind": "goals", "editable": True, "text": goals,
                              "source": f"/{mid}의 목표 ({src} — 모듈이 R&R 범위 안에서 직접 고침)"})
        for i, it in enumerate(items, 1):
            it["priority"] = i

        def join(xs):
            return "\n\n".join(f"# [{x['priority']}] {x['source']}\n\n{x['text']}" for x in xs)
        return {"inherited": inherited, "local": local, "items": items, "text": join(items),
                "inheritable": join([x for x in items if x["kind"] != "goals"]), "goals": goals}

    def text_sizes(self):
        """지금의 글 크기(issue #342) — 순 복잡도를 고정 기준선·절대 상한과 견주는 데 쓴다(AU 감사·Leader 매일 보고).
        모듈은 서로의 홈을 못 읽으니 엔진이 잰다. rules = 층 규칙 글자 수(이어받은 것·rules.md) · modules = 모듈별 홈 글 글자 수
        (CHARTER.md 등록본·RULES.md·GOALS.md·MODULE.md, prompt = 그 합, skills = skills/*/SKILL.md 합 — 글이 없는 모듈은 뺀다)
        · code_lines = 설치된 tf 패키지의 .py 줄 수."""
        n = lambda p: len(self._read(p))
        mods = {}
        for m in self.store.modules():
            root = m["root"]
            f = {"CHARTER.md": len((self.store.meta_get(f"charter:{m['id']}") or {}).get("text", "")),
                 self.MOD_RULES: n(os.path.join(root, self.MOD_RULES)), self.GOALS: n(os.path.join(root, self.GOALS)),
                 "MODULE.md": n(os.path.join(root, "MODULE.md"))}
            f["prompt"] = sum(f.values())
            sk = os.path.join(root, "skills")
            f["skills"] = sum(n(os.path.join(sk, d, "SKILL.md")) for d in (os.listdir(sk) if os.path.isdir(sk) else ()))
            if f["prompt"] or f["skills"]:
                mods["/" + m["id"]] = f
        lines = 0
        for root, dirs, names in os.walk(os.path.dirname(os.path.abspath(__file__))):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for x in names:
                if x.endswith(".py"):
                    with open(os.path.join(root, x), encoding="utf-8") as fh:
                        lines += sum(1 for _ in fh)
        return {"rules": {"inherited": n(os.path.join(self.dir, self.INHERITED_RULES)),
                          "local": n(os.path.join(self.dir, "rules.md"))},
                "modules": mods, "code_lines": lines}

    def rules_for(self, actor, module=None):
        """API용 — 기본은 부른 모듈 기준. 다른 모듈 기준(module)은 그 층 Leader·AU만(감사·R&R 승인에 쓴다)."""
        if module and "/" + module.lstrip("/") != actor:
            if actor not in (self.cfg["leader"], self.cfg["auditor"], "@outer"):
                raise TFError("다른 모듈의 규칙은 Leader·AU만 볼 수 있어요")
            if not self.store.module(module.lstrip("/")):
                raise TFError(f"{module} 모듈이 없어요")
            return self.rules("/" + module.lstrip("/"))
        return self.rules(actor)

    def _set_inherited(self, name, text, event):
        p = os.path.join(self.dir, name)
        text = (text or "").strip()
        old = self._read(p) if os.path.exists(p) else None
        if old == text:
            return False
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            f.write(text + "\n" if text else "")
        os.replace(p + ".tmp", p)
        self.event(event, chars=len(text))
        return True

    def set_inherited_rules(self, text):
        """연결부가 바깥에서 쌓인 규칙(바깥 규칙 + 이 모듈의 R&R·규칙)을 안쪽 층에 내려 준다. 바뀌었을 때만 쓴다."""
        return self._set_inherited(self.INHERITED_RULES, text, "rules.inherited")

    def set_inherited_goals(self, text):
        """연결부가 바깥 모듈의 목표를 안쪽 Leader의 기본 목표로 내려 준다(안쪽 Leader에 GOALS.md가 있으면 그것이 먼저)."""
        return self._set_inherited(self.INHERITED_GOALS, text, "goals.inherited")

    # --- 모듈 R&R(CHARTER.md): 등록본만 쓴다. 홈에서 고쳐도 반영되지 않고, Leader 승인 뒤 등록 담당이 update_charter ---
    def charter(self, mid=None, pack=None):
        """등록본과 홈의 CHARTER.md — Leader가 승인 decision의 data.charter(sha256 앞 12자)를 쓸 때 본다.
        pack을 주면 팩의 CHARTER.md(install·upgrade가 등록할 것)와 pack_hash도 본다(issue #62).
        이때 differs는 팩과 등록본의 차이 — install·upgrade가 R&R 승인(data.charter)을 요구하는 기준과 같다.
        설치 전 모듈이면 등록본·홈은 비어 있다."""
        src = None
        if pack:
            src = self.pack_path(pack)
            pid = mf.load(os.path.join(src, "module.toml"))["id"]
            if mid and mid.lstrip("/") != pid:
                raise TFError(f"팩의 모듈 ID({pid})가 {mid}와 달라요")
            mid = pid
        if not mid:
            raise TFError("모듈 ID 또는 팩 경로가 있어야 해요")
        m = self.store.module(mid)
        if not m and not src:
            raise TFError(f"{mid} 모듈이 없어요")
        reg = self.store.meta_get(f"charter:{mid}") or {}
        home = self._read(os.path.join(m["root"], self.CHARTER)) if m else ""
        r = {"module": mid, "installed": bool(m), "registered": reg.get("text", ""), "registered_hash": reg.get("hash"),
             "registered_at": reg.get("at"), "approval": reg.get("approval"),
             "home": home, "home_hash": self._hash(home), "differs": home != reg.get("text", "")}
        if src:
            text = self._read(os.path.join(src, self.CHARTER))
            r.update(pack=src, pack_text=text, pack_hash=self._hash(text),
                     differs=bool(text) and text != reg.get("text", ""),
                     files=self._pack_files_differ(src, m["root"]) if m else None)
        return r

    def _pack_files_differ(self, src, home):
        """팩에 있는데 홈에 없거나 내용이 다른 파일(issue #120) — 팩 변경을 홈에 옮길 때 무엇을 볼지."""
        out = []
        for root, dirs, names in os.walk(src):
            dirs[:] = sorted(x for x in dirs if x not in self.UPGRADE_SKIP)
            for n in sorted(names):
                rel = os.path.relpath(os.path.join(root, n), src)
                with open(os.path.join(src, rel), "rb") as f:
                    new = f.read()
                try:
                    with open(os.path.join(home, rel), "rb") as f:
                        same = f.read() == new
                except OSError:
                    same = False
                if not same:
                    out.append(rel)
        return out

    def _set_charter(self, mid, text, by, approval=None, event="module.charter_updated"):
        old = self.store.meta_get(f"charter:{mid}")
        with self.lock, self.store.tx():
            self.store.meta_set(f"charter:{mid}", {"text": text, "hash": self._hash(text), "by": by,
                                                   "approval": approval, "at": _now_iso(self.clock())} if text else None)
            self.store.meta_set(f"charter_warned:{mid}", None)
        self.event(event, module=mid, by=by, approval=approval, first=not (old or {}).get("text"),
                   hash=(self._hash(text) or "")[:12] or None, summary=self._first_line(text) or "(R&R 지움)")
        # 등록본이 바뀌면 그 모듈의 끝나지 않은 R&R incident는 낡았다 — 엔진이 닫는다(아직 다르면 깨울 때 새로 보낸다)
        for r in self.store.db.execute("SELECT id, data FROM tickets WHERE from_addr='@engine' AND kind='incident' "
                                       "AND status NOT IN ('done','dropped','cancelled')").fetchall():
            b = json.loads(r["data"] or "{}")
            if b.get("kind") == "charter_drift" and b.get("module") == mid:
                self.cancel("@engine", r["id"], "R&R 등록본이 반영됨" + (f"(승인 티켓 {approval})" if approval else ""))

    def _check_decision_charter(self, data, up):
        """decision을 보낼 때 R&R 승인(data.charter)이 반영 단계에서 거절될 모양이면 미리 거절한다 — 승인 뒤에야
        update_charter에서 거절돼 다시 묻던 일을 막는다(issue #377·#405).
        - data.charter가 있으면(받는 쪽 무관): 모듈은 하나, 값은 그 모듈 홈 CHARTER.md 전문 또는 home_hash 앞 12자 이상.
          홈이 등록본과 같으면(R&R 변경이 팩에 있음 — install·upgrade) 값이 sha256 앞 12자 이상 꼴인지만 본다.
        - @up decision에 data.charter가 없으면: data.module 중 홈 CHARTER.md가 등록본과 다른 모듈이 있을 때 거절한다.
          R&R이 그대로인 모듈(계약·설치·삭제 승인)은 data.charter 없이 그대로 보낸다.
        - data.module이 있는 @up decision은 무엇을 승인받는지 data.approves로 밝힌다. "charter"면 홈이 등록본과 같아도
          data.charter가 있어야 한다 — 홈을 고치기 전에 R&R 변경을 먼저 묻는 틈을 막는다(issue #409)."""
        data = data if isinstance(data, dict) else {}
        got, want = data.get("module"), data.get("charter")
        mods = [m.strip() for m in got.split(",")] if isinstance(got, str) else got if isinstance(got, list) else []
        mods = [mid for mid in (str(m).strip().lstrip("/") for m in mods) if mid]
        if up and mods and data.get("approves") not in ("charter", "contract", "install", "uninstall"):
            raise TFError("data.module이 있는 @up decision은 무엇을 승인받는지 data.approves에 밝혀야 해요 — "
                          "charter(R&R 변경) · contract(계약 변경) · install(설치·코드 갱신) · uninstall(빼기) 중 하나. "
                          "모듈 등록에 쓸 승인이 아니면 data.module을 빼세요")
        if want is not None:
            if not isinstance(want, str) or not want.strip() or len(mods) != 1:
                raise TFError("R&R 승인은 모듈마다 decision 하나예요 — data.module에 모듈 하나, data.charter에 "
                              "그 모듈의 tf charter home_hash(팩이면 --pack의 pack_hash) 앞 12자를 넣어 보내세요")
            mid, want = mods[0], want.strip()
            m = self.store.module(mid)
            home = self._read(os.path.join(m["root"], self.CHARTER)) if m else ""
            h = self._hash(home) or ""
            if home and (want == home or (len(want) >= 12 and h.startswith(want.lower()))):
                return
            if m and home and home != (self.store.meta_get(f"charter:{mid}") or {}).get("text", ""):
                raise TFError(f"data.charter가 {mid}의 홈 CHARTER.md와 달라요 — tf charter {mid}의 home_hash 앞 12자"
                              f"(지금 {h[:12]})를 넣어 보내세요")
            if not re.fullmatch(r"[0-9a-fA-F]{12,64}", want):
                raise TFError(f"data.charter는 sha256 앞 12자 이상이어야 해요(받은 값 {want[:30]!r}) — "
                              f"tf charter {mid}의 home_hash(팩이면 --pack의 pack_hash) 앞 12자를 넣어 보내세요")
            return
        if not up:
            return
        for mid in mods:
            m = self.store.module(mid) if mid else None
            if not m:
                continue
            home = self._read(os.path.join(m["root"], self.CHARTER))
            if home and home != (self.store.meta_get(f"charter:{mid}") or {}).get("text", ""):
                raise TFError(f"{mid}의 홈 CHARTER.md가 등록본과 달라요 — R&R 변경 승인이면 data.charter"
                              f"(tf charter {mid}의 home_hash 앞 12자, 지금 {self._hash(home)[:12]})를 넣어 보내세요")
        if mods and data["approves"] == "charter":
            raise TFError(f"R&R 변경 승인(data.approves=charter)에는 data.charter가 있어야 해요 — 먼저 홈 CHARTER.md를 "
                          f"고치고 tf charter {mods[0]}의 home_hash(팩이면 --pack의 pack_hash) 앞 12자를 넣어 보내세요")

    def _check_charter_approval(self, approval, mid, text):
        """R&R 변경 승인: 그 층 Leader가 done 한 decision(data.module, data.charter). Leader 자신의 R&R은 사람 승인.
        data.charter는 승인한 CHARTER.md 전문 또는 sha256 앞 12자 이상 — 승인한 것과 다른 내용이 반영되지 않게."""
        t = self._check_approval(approval, mid, "human" if "/" + mid == self.cfg["leader"] else "leader")
        want = (t["data"] or {}).get("charter")
        if not isinstance(want, str) or not want.strip():
            raise TFError("승인 티켓에 data.charter(승인한 CHARTER.md 전문 또는 sha256 앞 12자 이상)가 있어야 해요")
        want, h = want.strip(), self._hash(text) or ""
        if not (want == text or (len(want) >= 12 and h.startswith(want.lower()))):
            raise TFError(f"승인한 R&R(data.charter)이 반영할 CHARTER.md와 달라요(지금 sha256 {h[:12] or '없음'})")

    def update_charter(self, actor, mid, approval):
        """홈의 CHARTER.md를 등록본으로 — 등록 담당(DV) 또는 바깥(사람)만. 처음 등록(옛 설치본 옮기기)도 같은 길.
        반영되면 module.charter_updated — Leader는 이것을 사람에게 가는 보고에 반드시 넣는다."""
        if actor not in (self.cfg["registrar"], "@outer"):
            raise TFError(f"R&R 반영은 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        c = self.charter(mid)
        if not c["differs"]:
            raise TFError("바뀐 R&R이 없어요(홈의 CHARTER.md가 등록본과 같아요)")
        if actor != "@outer":
            self._check_charter_approval(approval, mid, c["home"])
        self._set_charter(mid, c["home"], actor, approval)
        self._changed()
        return {"module": mid, "first": not c["registered"], "hash": (c["home_hash"] or "")[:12] or None}

    def _approval_open(self, mid, action, text=None):
        """그 모듈의 승인 흐름이 열려 있나 — data.module이 그 모듈인 열린 decision, 또는 등록을 기다리는 열린
        등록 담당 ops(action, target = 그 모듈). 열려 있으면 drift incident는 헛알림이다(issue #191).
        R&R(text = 홈 CHARTER.md)은 지금 홈 내용을 승인한 done decision도 열림으로 본다 — 승인 뒤 등록 전 틈(issue #296).
        홈이 코어 팩의 CHARTER.md와 같고 업그레이드 incident가 열려 있어도 열림 — 그 incident가 이미 알렸다(issue #334)."""
        if text is not None:
            if text and text == self._read(os.path.join(self.PACKS_DIR, mid, self.CHARTER)) and any(
                    json.loads(r["data"] or "{}").get("kind") == "upgraded"
                    for r in self.store.db.execute("SELECT data FROM tickets WHERE from_addr='@engine' AND kind='incident' "
                                                   "AND status NOT IN ('done','dropped','cancelled')").fetchall()):
                return True
            for r in self.store.db.execute("SELECT id FROM tickets WHERE kind='decision' AND status='done' "
                                           "AND data LIKE '%\"charter\"%'").fetchall():
                try:
                    self._check_charter_approval(r["id"], mid, text)
                    return True
                except TFError:
                    pass
        for r in self.store.db.execute("SELECT kind, to_addr, data FROM tickets WHERE kind IN ('decision','ops') "
                                       "AND status NOT IN ('done','dropped','cancelled')").fetchall():
            b = json.loads(r["data"] or "{}")
            if r["kind"] == "decision" and b.get("module") == mid:
                return True
            if (r["kind"] == "ops" and r["to_addr"] == self.cfg["registrar"]
                    and b.get("action") == action and b.get("target") == mid):
                return True
        return False

    def _drift_sig(self, mid, sig, action, text=None):
        """drift 알림 표시 값 — 승인 흐름이 열려 있으면 'pending:'을 붙여 incident 없이 사건만 한 번 남기고,
        흐름이 거절·취소되면 표시가 달라 다음 깨어남 때 incident가 나온다(issue #191)."""
        return f"pending:{sig}" if self._approval_open(mid, action, text) else sig

    def _watch_home_docs(self, mid, root):
        """깨울 때마다: R&R이 등록본과 다르면 Leader에 incident(내용마다 한 번), 규칙·목표가 바뀌면 사건을 남긴다."""
        reg = (self.store.meta_get(f"charter:{mid}") or {}).get("text", "")
        home = self._read(os.path.join(root, self.CHARTER))
        if home != reg:
            sig = self._drift_sig(mid, self._hash(home) or "-", "update_charter", home)
            if self.store.meta_get(f"charter_warned:{mid}") != sig:
                with self.store.tx():
                    self.store.meta_set(f"charter_warned:{mid}", sig)
                first = not reg
                self.event("module.charter_drift", module=mid, by="@engine", first=first,
                           reason="홈의 CHARTER.md가 등록본과 달라요(반영 전까지 등록본으로 동작)")
                if not sig.startswith("pending:"):
                    self.incident(mid, ("홈에 CHARTER.md(R&R)가 생겼는데 아직 등록되지 않았어요" if first else
                                        "홈의 CHARTER.md(R&R)가 등록본과 달라요") +
                                  f" — 반영 전까지 {'R&R 없이' if first else '등록본으로'} 동작해요. R&R은 모듈이 못 고쳐요. "
                                  "바꾸려면 Leader가 승인 decision(data.module, data.charter = 승인한 내용의 sha256 앞 12자)을 "
                                  "남기고 등록 담당이 update_charter로 반영해요", kind="charter_drift")
        elif self.store.meta_get(f"charter_warned:{mid}"):
            with self.store.tx():
                self.store.meta_set(f"charter_warned:{mid}", None)
        for name, key in ((self.MOD_RULES, "rules"), (self.GOALS, "goals")):
            text = self._read(os.path.join(root, name))
            h, old = self._hash(text) or "-", self.store.meta_get(f"{key}_hash:{mid}")
            if old == h:
                continue
            with self.store.tx():
                self.store.meta_set(f"{key}_hash:{mid}", h)
            if old is not None:  # 처음 본 것(등록 전부터 있던 것)은 기록만
                self.event(f"module.{key}_changed", module=mid, chars=len(text),
                           summary=self._first_line(text) or "(지움)")

    # ------------------------------------------------------------------ 레지스트리
    def register(self, manifest_path):
        m = mf.load(manifest_path)
        was_paused = self.store.meta_get(f"paused:{m['id']}", False)
        with self.lock, self.store.tx() as db:
            db.execute("INSERT INTO modules(id,version,manifest,root,registered_at,active) VALUES(?,?,?,?,?,1) "
                       "ON CONFLICT(id) DO UPDATE SET version=excluded.version, manifest=excluded.manifest, "
                       "root=excluded.root, active=1",
                       (m["id"], m["version"], json.dumps(m, ensure_ascii=False), m["root"], self.clock()))
            self.store.meta_set(f"paused:{m['id']}", False)
            self.store.meta_set(f"pause_info:{m['id']}", None)
            self._set_timers(db, m["id"], m["timers"])
        self.event("module.registered", module=m["id"], version=m["version"])
        # R&R은 처음 등록할 때만 등록본으로 저장한다 — 다시 등록해도(연결부가 안쪽 모듈을 매번 등록) 덮어쓰지 않는다
        charter = self._read(os.path.join(m["root"], self.CHARTER))
        if charter and not self.store.meta_get(f"charter:{m['id']}"):
            self._set_charter(m["id"], charter, "@engine", event="module.charter_registered")
        with self.store.tx():
            for name, key in ((self.MOD_RULES, "rules"), (self.GOALS, "goals")):
                if self.store.meta_get(f"{key}_hash:{m['id']}") is None:
                    self.store.meta_set(f"{key}_hash:{m['id']}",
                                        self._hash(self._read(os.path.join(m["root"], name))) or "-")
        if was_paused:
            self.event("module.resumed", module=m["id"], by="@engine", reason="재등록")
        return m["id"]

    # --- 멈추기·다시 켜기(issue #27): 사람(@outer)이나 그 층 Leader만. 누가·왜를 관찰 기록에 남긴다 ---
    def paused(self, mid):
        """멈춰 있으면 {"by","reason","at"}, 아니면 None."""
        if not self.store.meta_get(f"paused:{mid}", False):
            return None
        return self.store.meta_get(f"pause_info:{mid}") or {"by": None, "reason": None, "at": None}

    def set_paused(self, mid, by, reason=""):
        """멈춤 표시 + module.paused 기록. 엔진(연속 실패)도 같은 길로 by="@engine"."""
        info = {"by": by, "reason": reason or None, "at": _now_iso(self.clock())}
        with self.lock, self.store.tx():
            self.store.meta_set(f"paused:{mid}", True)
            self.store.meta_set(f"pause_info:{mid}", info)
        self.event("module.paused", module=mid, by=by, reason=reason or None)
        return info

    def pause(self, actor, mid, reason=""):
        """모듈 실행을 멈춘다. 지금 떠 있는 실행은 끊지 않는다 — 다음 디스패치부터 깨우지 않는다.
        멈춘 동안에도 티켓(타이머 티켓 포함)은 쌓이고, 다시 켜면 그대로 처리된다."""
        if actor not in (self.cfg["leader"], "@outer"):
            raise TFError("멈추기는 사람이나 그 층의 Leader만 해요")
        if not self.store.module(mid):
            raise TFError(f"{mid} 모듈이 없어요")
        if self.paused(mid):
            raise TFError(f"{mid}는 이미 멈춰 있어요")
        return {"module": mid, "paused": True, **self.set_paused(mid, actor, reason)}

    def resume(self, actor, mid, reason=""):
        if actor not in (self.cfg["leader"], "@outer"):
            raise TFError("다시 켜기는 사람이나 그 층의 Leader만 해요")
        if not self.store.module(mid):
            raise TFError(f"{mid} 모듈이 없어요")
        if not self.paused(mid):
            raise TFError(f"{mid}는 멈춰 있지 않아요")
        with self.lock, self.store.tx():
            self.store.meta_set(f"paused:{mid}", False)
            self.store.meta_set(f"pause_info:{mid}", None)
        self.event("module.resumed", module=mid, by=actor, reason=reason or None)
        self._changed()
        return {"module": mid, "paused": False}

    # --- 인스턴스 전체 멈춤(issue #448): 사람만. 멈춘 동안 새 실행·타이머·자동 업그레이드가 없다 ---
    # meta instance:paused = {"by","reason","at"} — 엔진을 다시 띄워도 남는다.
    # meta instance:resuming = 다시 켰고 아직 업그레이드 한 번을 안 끝냄 — 그동안도 새 실행을 시작하지 않는다.
    INSTANCE_PAUSED_NOTICE = "인스턴스가 멈춰 있어 다시 켜야 처리돼요"

    def instance_paused(self):
        """멈춰 있으면 {"by","reason","at"}, 아니면 None."""
        return self.store.meta_get("instance:paused")

    def instance_holding(self):
        """새 실행·타이머를 쉬는 때 — 멈춤 중이거나, 다시 켜며 업그레이드하는 중."""
        return bool(self.instance_paused() or self.store.meta_get("instance:resuming"))

    def _node_state(self):
        try:  # 노드 목록(보기용) state를 바로 고친다 — 실패해도 하트비트가 곧 고친다
            nodes.set_state(self)
        except (OSError, ValueError):
            pass

    def pause_instance(self, actor, reason=""):
        """인스턴스 전체를 멈춘다. 지금 떠 있는 실행은 끊지 않는다. 티켓(사람 지시 포함)은 받아 둔다."""
        if actor != "@outer":
            raise TFError("인스턴스 멈추기는 사람만 해요")
        if self.instance_paused():
            raise TFError("인스턴스가 이미 멈춰 있어요")
        info = {"by": actor, "reason": reason or None, "at": _now_iso(self.clock())}
        with self.lock, self.store.tx():
            self.store.meta_set("instance:paused", info)
        self.event("instance.paused", by=actor, reason=reason or None)
        self._node_state()
        self._changed()
        return {"paused": True, **info}

    def resume_instance(self, actor, reason=""):
        """다시 켠다 — 타이머는 지금부터 다음 회차로 잡고(놓친 회차는 몰아 돌리지 않음),
        엔진이 다음 하트비트에 tf를 한 번 업그레이드한 뒤 실행을 푼다(resume_tick)."""
        if actor != "@outer":
            raise TFError("인스턴스 다시 켜기는 사람만 해요")
        if not self.instance_paused():
            raise TFError("인스턴스가 멈춰 있지 않아요")
        now = self.clock()
        with self.lock, self.store.tx() as db:
            self.store.meta_set("instance:paused", None)
            self.store.meta_set("instance:resuming", {"by": actor, "at": _now_iso(now)})
            for tm in db.execute("SELECT * FROM timers").fetchall():
                db.execute("UPDATE timers SET next_at=? WHERE module=? AND name=?",
                           (self._timer_next(dict(tm), now), tm["module"], tm["name"]))
        self.event("instance.resumed", by=actor, reason=reason or None)
        self._node_state()
        self._changed()
        return {"paused": False, "upgrade": "pending"}

    def resume_tick(self, now):
        """다시 켠 뒤 하트비트 — 업그레이드 한 번을 별도 스레드로 시작한다(끝나면 instance:resuming을 지운다)."""
        if not self.store.meta_get("instance:resuming") or (self._upgrading and self._upgrading.is_alive()):
            return
        self._upgrading = threading.Thread(target=self._resume_upgrade, daemon=True)
        self._upgrading.start()

    def _resume_upgrade(self):
        try:
            if self.auto_upgrade and not self.restart_request():
                self._auto_upgrade()  # 밀린 커밋 전부 — 팩·마이그레이션 티켓은 다시 뜬 뒤 upgrade_started가 한 번에 낸다
        finally:
            with self.store.tx():
                self.store.meta_set("instance:resuming", None)
                self.store.meta_set("upgrade:next_at", cron.next_after(self.cfg["upgrade_cron"], self.clock()))
            self.event("instance.resume_upgraded", restart=bool(self.restart_request()))
            self._changed()

    # --- 재시작 요청(issue #33): 등록 담당·Leader·사람만. 엔진은 지금 도는 실행이 끝나기를 기다렸다가 스스로 다시 뜬다 ---
    def request_restart(self, actor, reason=""):
        """재시작을 예약한다. 요청한 실행은 기다리지 않고 바로 끝내면 된다.
        예약되면 새 실행을 시작하지 않고(티켓·타이머 티켓은 쌓인다), oneshot 실행이 모두 끝나면 서비스가 다시 뜬다.
        자동 업그레이드(@engine)는 한동안 새 실행을 계속 띄운다(restart_holding, issue #227)."""
        if actor not in (self.cfg["registrar"], self.cfg["leader"], "@outer", "@engine"):  # @engine: 자동 업그레이드(#122)
            raise TFError(f"재시작 요청은 등록 담당({self.cfg['registrar'] or '없음'})·Leader·사람만 해요")
        req = {"by": actor, "reason": reason or None, "at": _now_iso(self.clock())}
        with self.lock, self.store.tx():
            self.store.meta_set("restart_request", req)
        self.event("engine.restart_requested", by=actor, reason=reason or None)
        self._changed()
        return {"restart": "pending", **req}

    def restart_request(self):
        """예약된 재시작 {"by","reason","at"} 또는 None."""
        return self.store.meta_get("restart_request")

    RESTART_HOLD_AFTER = 30 * 60  # 자동 업그레이드 재시작은 이만큼 새 실행을 계속 띄우며 층이 빌 때를 기다린다(issue #227)
    RESTART_DRAIN_MAX = 10 * 60   # 그다음 새 실행을 멈추고 층을 비우는 시간 상한 — 넘으면 다시 띄운다(issue #312)

    def restart_holding(self):
        """새 실행을 멈출 재시작 예약이 있나. 사람·Leader·등록 담당의 재시작은 바로 멈춘다(issue #33).
        자동 업그레이드(@engine)는 RESTART_HOLD_AFTER 동안 새 실행을 계속 띄우고, 그사이 oneshot 실행이 모두 끝나면
        그때 다시 뜬다 — 오래 도는 실행 하나 때문에 층 전체가 멈추지 않게. 넘으면 RESTART_DRAIN_MAX 동안 멈추고
        도는 실행이 끝나기를 기다린다. 그래도 안 끝나면 다시 띄우는 구간으로 돌아가 이를 되풀이한다(issue #312)."""
        if not self.restart_request():
            return False
        age = self._auto_restart_age()
        return age is None or age % (self.RESTART_HOLD_AFTER + self.RESTART_DRAIN_MAX) >= self.RESTART_HOLD_AFTER

    def restart_waits_await(self):
        """도는 tf await 명령도 기다릴 재시작 예약인가 — 자동 업그레이드(@engine)만, 예약 뒤 RESTART_HOLD_AFTER까지
        한 번(issue #553). 머지가 잇따를 때 긴 명령이 되풀이해 처음부터 다시 돌지 않게 한다."""
        age = self._auto_restart_age()
        return age is not None and age < self.RESTART_HOLD_AFTER

    def _auto_restart_age(self):
        """자동 업그레이드(@engine)가 재시작을 예약한 뒤 지난 초. 그런 예약이 없거나 시각을 못 읽으면 None."""
        req = self.restart_request()
        if not req or req.get("by") != "@engine":
            return None
        try:
            return self.clock() - datetime.datetime.strptime(req["at"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except (KeyError, TypeError, ValueError):
            return None

    def clear_restart(self):
        with self.lock, self.store.tx():
            self.store.meta_set("restart_request", None)

    # --- tf 자가 업그레이드(issue #120): 설치본과 따라가는 곳(보통 main)을 커밋으로 비교·다시 설치 ---
    # base = 팩 변경을 마지막으로 넘긴 커밋(meta upgrade:base). 설치본이 이미 새것이어도(tftf처럼 머지마다 다시 설치)
    # base 뒤로 바뀐 코어 팩 파일이 있으면 알린다. upgrade가 base를 앞으로 옮긴다.
    def upgrade_check(self, actor):
        """{"installed","latest","new_version","base","commits","packs","pending"} — pending이면 Leader가 판단할 것이 있다."""
        if actor not in (self.cfg["registrar"], self.cfg["leader"], "@outer"):
            raise TFError(f"버전 확인은 등록 담당({self.cfg['registrar'] or '없음'})·Leader·사람만 해요")
        try:
            inst = upgrade_mod.installed()
            if not inst:
                raise TFError("tf가 git에서 pip로 설치된 것이 아니라 비교할 수 없어요(소스 실행·편집 설치)")
            # 따라갈 곳(보통 main)은 엔진이 기억한다 — 커밋으로 설치하면(올리기·되돌리기) 설치본에 SHA만 남는다(issue #162)
            ref = inst["ref"]
            if upgrade_mod.is_commit(ref):
                ref = self.store.meta_get("upgrade:ref") or "HEAD"
            elif ref != self.store.meta_get("upgrade:ref"):
                with self.store.tx():
                    self.store.meta_set("upgrade:ref", ref)
            head = upgrade_mod.latest(inst["url"], ref)
        except upgrade_mod.UpgradeError as ex:
            raise TFError(f"새 버전을 확인하지 못했어요: {ex}")
        base = self.store.meta_get("upgrade:base")
        if not base:  # 처음 — 지금 설치본까지는 넘긴 것으로 친다
            base = inst["commit"]
            with self.store.tx():
                self.store.meta_set("upgrade:base", base)
        r = {"url": inst["url"], "ref": ref, "installed": inst["commit"], "latest": head,
             "new_version": inst["commit"] != head, "base": base, "commits": [], "packs": {}, "migrations": [],
             "previous": self.store.meta_get("upgrade:previous")}
        if base != head:
            r.update(upgrade_mod.compare(inst["url"], base, head))
        r["pending"] = r["new_version"] or bool(r["packs"])
        return r

    def upgrade(self, actor, reason="", auto=False):
        """새 버전이면 venv에 다시 설치 → 설치본이 latest와 같은지 확인 → 재시작 요청. 등록 담당·사람·엔진(주기 확인)만.
        설치가 안 되거나 설치본이 다르면 이전 커밋으로 다시 설치하고 실패를 돌려준다(issue #122).
        재시작 뒤 새 버전을 시험하고 안 되면 되돌리는 것은 upgrade_switch. auto(주기 확인)는 새 버전만 올리고
        팩 변경을 넘긴 지점(base)은 여기서 옮기지 않는다 — 새 버전이 뜨면 upgrade_started가 Leader에 티켓으로 넘기며 옮긴다(issue #209)."""
        if actor not in (self.cfg["registrar"], "@outer", "@engine"):
            raise TFError(f"업그레이드는 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        c = self.upgrade_check("@outer")
        if auto and not c["new_version"]:
            return None
        if c["new_version"]:
            try:
                upgrade_mod.reinstall(c["url"], c["latest"])  # 브랜치가 아니라 확인한 커밋 — 그 사이 main이 움직여도(issue #162)
                now = (upgrade_mod.installed() or {}).get("commit")
                err = None if now == c["latest"] else f"설치본 {(now or '없음')[:7]} ≠ 새 버전 {c['latest'][:7]}"
            except upgrade_mod.UpgradeError as ex:
                err = f"다시 설치하지 못했어요: {ex}"
            if err:
                self._upgrade_failed(actor, c, err + " — 재시작하지 않았어요")
                raise TFError(err + " — 재시작하지 않았어요")
            self._upgrade_marker({"from": c["installed"], "to": c["latest"], "url": c["url"], "by": actor,
                                  "base": c["base"], "commits": c["commits"], "packs": c["packs"],
                                  "migrations": c.get("migrations"), "settings": c.get("settings")})
        with self.lock, self.store.tx():
            if c["new_version"]:
                self.store.meta_set("upgrade:previous", c["installed"])  # 되돌릴 때 쓸 이전 설치본
            if not auto:
                self.store.meta_set("upgrade:base", c["latest"])
        restart, settings = None, []
        if c["new_version"]:  # engine.upgraded는 새 버전이 뜬 뒤에 남긴다(upgrade_started)
            restart = self.request_restart(actor, reason or f"tf {c['installed'][:7]} → {c['latest'][:7]}")
        else:  # base만 옮긴다 — 팩 설정 변경은 지금 묻는다(issue #314)
            settings, applied = self._pack_settings_tickets(c["base"], c["latest"], c.get("settings"))
            self.event("engine.upgraded", by=actor, **{k: c[k] for k in ("installed", "latest", "base", "packs")},
                       reinstalled=False, settings_tickets=settings, already_applied=applied)
        return {"from": c["installed"], "to": c["latest"], "reinstalled": c["new_version"], "restart": restart,
                "commits": c["commits"], "packs": c["packs"], "settings_tickets": settings}

    # 재시작을 넘어 이어지는 업그레이드 기록 — DB가 아니라 파일(되돌릴 때 DB를 사본으로 바꾸므로)
    def _upgrade_marker(self, m=None, remove=False):
        p = os.path.join(self.dir, "upgrade.json")
        if remove:
            if os.path.exists(p):
                os.remove(p)
        elif m is not None:
            with open(p + ".tmp", "w", encoding="utf-8") as f:
                json.dump(m, f, ensure_ascii=False)
            os.replace(p + ".tmp", p)
        else:
            try:
                with open(p, encoding="utf-8") as f:
                    return json.load(f)
            except (OSError, ValueError):
                return None

    def _upgrade_failed(self, actor, c, reason):
        """이전 커밋으로 다시 설치하고 실패를 남긴다 — 관찰 기록 engine.upgrade_failed, Leader에 incident(issue #122).
        같은 from→to는 새 버전이 뜨기(upgrade_started) 전까지 incident 한 번 — 되돌리기까지 실패해 나빠졌을 때만
        다시 보낸다(meta upgrade:install_failed, issue #278)."""
        frm, to = c["installed"], c["latest"]
        try:
            upgrade_mod.reinstall(c["url"], frm)
            rolled = (upgrade_mod.installed() or {}).get("commit") == frm
        except upgrade_mod.UpgradeError as ex:
            rolled, reason = False, f"{reason} / 되돌리기 실패: {ex}"
        prev = self.store.meta_get("upgrade:install_failed")
        same = bool(prev) and prev["from"] == frm and prev["to"] == to
        send = not same or (prev["rolled"] and not rolled)
        with self.store.tx():
            self.store.meta_set("upgrade:install_failed",
                                {"from": frm, "to": to, "rolled": rolled and (not same or prev["rolled"])})
        self.event("engine.upgrade_failed", by=actor, reason=reason, installed=frm, latest=to, rolled_back=rolled,
                   notified=send)
        if send and self._mod(self.cfg["leader"]):
            title = f"tf 업그레이드 실패 {frm[:7]} → {to[:7]}" + (" — 이전 버전으로 되돌렸다" if rolled else " — 되돌리지 못함")
            body = (f"엔진이 tf를 `{frm[:7]}`에서 `{to[:7]}`로 올리다 실패했어요.\n\n{reason}\n\n"
                    + ("이전 버전으로 다시 설치했어요. 다음 주기에 다시 시도해요."
                       if rolled else "**이전 버전으로 되돌리지 못했어요** — 설치본을 사람이 확인해야 해요.")
                    + "\n\n같은 업그레이드의 실패는 새 버전이 뜨기 전까지 다시 알리지 않아요(되돌리기까지 실패하면 다시 알려요).")
            self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                             {"module": "@engine", "reason": reason})

    def upgrade_tick(self, now):
        """[upgrade] cron 주기마다 새 버전 확인·올리기를 별도 스레드로(다시 설치가 몇 분 걸려 하트비트를 막지 않게)."""
        if not self.auto_upgrade or (self._upgrading and self._upgrading.is_alive()) or self.restart_request():
            return
        due = self.store.meta_get("upgrade:next_at")
        nxt = cron.next_after(self.cfg["upgrade_cron"], now)
        if due is not None and now < due:
            if due > nxt:  # 주기가 짧아졌다(옛 설정·옛 기본값으로 잡은 시각) — 지금 주기로 다시(issue #130)
                with self.store.tx():
                    self.store.meta_set("upgrade:next_at", nxt)
            return
        with self.store.tx():
            self.store.meta_set("upgrade:next_at", nxt)
        if due is None:  # 처음 — 다음 주기부터
            return
        self._upgrading = threading.Thread(target=self._auto_upgrade, daemon=True)
        self._upgrading.start()

    def _auto_upgrade(self):
        try:
            if upgrade_mod.installed():  # 소스 실행·편집 설치는 올릴 것이 없다
                self.upgrade("@engine", auto=True)
        except TFError as ex:  # 설치 실패는 upgrade가 이미 남겼다 — 확인 실패(네트워크 등)만 기록하고 다음 주기에
            installing = str(ex).endswith("재시작하지 않았어요")
            if not installing:
                self.event("engine.upgrade_failed", by="@engine", reason=str(ex), rolled_back=False)
            self._upgrade_streak(str(ex), told=installing)
            return
        self._upgrade_streak(None)

    UPGRADE_ALERT_AFTER = 3  # 주기 확인이 이만큼 연속 실패하면 Leader에 incident 한 번(issue #170)

    def _upgrade_streak(self, reason, told=False):
        """주기 확인의 연속 실패를 센다(meta upgrade:failing). 성공(reason None)이면 0으로.
        UPGRADE_ALERT_AFTER회째에 Leader에 incident를 한 번 보내고, 성공하기 전에는 다시 보내지 않는다(issue #81처럼 쌓이지 않게).
        told = 설치 실패라 _upgrade_failed가 이미 incident를 보냈다."""
        s = self.store.meta_get("upgrade:failing")
        if reason is None:
            if s:
                with self.store.tx():
                    self.store.meta_set("upgrade:failing", None)
            return
        s = s or {"count": 0, "since": self.clock(), "alerted": False}
        s.update(count=s["count"] + 1, reason=reason, alerted=s["alerted"] or told)
        send = not s["alerted"] and s["count"] >= self.UPGRADE_ALERT_AFTER and bool(self._mod(self.cfg["leader"]))
        if send:
            s["alerted"] = True
        with self.store.tx():
            self.store.meta_set("upgrade:failing", s)
        if send:
            since = time.strftime("%Y-%m-%d %H:%M", time.localtime(s["since"]))
            body = (f"엔진의 주기 업그레이드 확인이 {since}부터 {s['count']}회 연속 실패했어요. "
                    "서비스는 지금 설치본으로 돌지만, 이대로면 새 버전(엔진 수정)을 받지 못해요.\n\n"
                    f"## 마지막 실패 이유\n{reason}\n\n"
                    "사람이 설치본을 확인해 풀어야 할 수 있어요. 성공하기 전에는 이 알림을 다시 보내지 않아요.")
            self.engine_send("@engine", self.cfg["leader"], "incident",
                             f"tf 자동 업그레이드가 {s['count']}회 연속 실패 — 새 버전을 받지 못하고 있다", body,
                             {"module": "@engine", "reason": reason})

    def upgrade_switch(self):
        """재시작 직전(도는 실행이 다 끝나 엔진이 멈춘 뒤, 다시 뜨기 전) — `taskforce run`이 부른다(issue #122).
        업그레이드 재시작이면 DB 사본을 뜨고 새 설치본을 별도 프로세스로 시험한다(엔진 열기·board 읽기).
        안 되면 지금 메모리에 있는 이 코드가 되돌린다: 이전 커밋으로 다시 설치 → 새 엔진이 DB를 옮겼으면 사본 복원.
        그다음 부른 쪽이 다시 뜬다(성공이면 새 버전, 실패면 이전 버전)."""
        m = self._upgrade_marker()
        if not m or m.get("verified"):
            return None
        os.makedirs(self.backup_dir, exist_ok=True)
        backup = os.path.join(self.backup_dir, f"pre-upgrade-{m['from'][:7]}-"
                              + time.strftime("%Y%m%d-%H%M%S", time.localtime(self.clock())) + ".db")
        self.store.backup(backup)  # 보존 정리(tickets-*)와 이름이 달라 지워지지 않는다
        # DB 사본과 같은 시점의 설정 영역 커밋(issue #403) — 시험 중엔 실행이 없어 홈이 바뀌지 않으니 되돌릴 때 이 커밋이 짝이다
        config = self.vcs_snapshot("@engine", f"@engine: 업그레이드 {m['from'][:7]} → {m['to'][:7]} 직전 설정 영역")
        version = self.store.version()
        err = upgrade_mod.verify(self.project)
        if err is None:
            self._upgrade_marker({**m, "verified": True, "backup": backup, "config_commit": config})
            return {"ok": True, "backup": backup, "config_commit": config}
        self._upgrade_marker(remove=True)
        restored = self.store.version() != version
        if restored:  # 새 엔진이 DB 스키마를 올렸다 — 이전 엔진은 열지 못하니 사본으로
            path = self.store.path
            self.store.db.conn.close()
            for x in ("-wal", "-shm"):
                if os.path.exists(path + x):
                    os.remove(path + x)
            shutil.copyfile(backup, path)
            self.store = Store(path, self.clock)
        self._upgrade_failed(m["by"], {"installed": m["from"], "latest": m["to"], "url": m["url"]},
                             f"새 버전 시험 실패(엔진 열기·board 읽기): {err}"
                             + (f" — DB를 사본 {os.path.basename(backup)}으로 되돌림" if restored else "")
                             + (f" · 같은 시점 설정 영역 = 인스턴스 레포 커밋 {config[:7]}" if config else ""))
        return {"ok": False, "reason": err, "db_restored": restored, "config_commit": config}

    def upgrade_started(self, synced=None):
        """다시 뜬 엔진이 engine.started 뒤에 부른다 — 시험을 통과한 업그레이드면 engine.upgraded(from → to)와
        Leader에 incident(data.kind = "upgraded") 하나: 바뀐 것·이행할 일(issue #209). 팩 변경을 넘겼으니 base도 옮긴다
        — 비교하지 못했으면(옛 마커·gh 실패) 새 코드로 한 번 다시 비교하고, 그래도 못 하면 base를 두어 다시 알리게 한다(issue #213).
        바뀐 코어 팩 파일도 이행할 일도 없으면 티켓 없이 기록(commits, notified=False)만 남긴다(issue #231).
        바뀐 팩 파일을 엔진이 모두 홈에 반영했고 이행할 일이 없어도 같다 — Leader가 할 일이 없다(issue #419).
        synced = sync_pack_files가 홈에 반영한 파일 — 업그레이드 티켓에 표시하고, 티켓이 없으면 따로 알린다(issue #317)."""
        m = self._upgrade_marker()
        if not m:
            self._pack_files_ticket(synced)
            return None
        self._upgrade_marker(remove=True)
        with self.store.tx():
            self.store.meta_set("upgrade:install_failed", None)  # 새 버전이 떴다 — 다음 실패는 다시 알린다(issue #278)
        if m.get("commits") is None and m.get("url"):  # 옛 버전이 쓴 마커·비교 실패 — 새 코드로 한 번 더(issue #213)
            m["base"] = m.get("base") or self.store.meta_get("upgrade:base") or m["from"]
            m.update(upgrade_mod.compare(m["url"], m["base"], m["to"]))
        commits, packs, synced = m.get("commits"), m.get("packs"), synced or {}
        covered = bool(packs) and all(f in synced.get(k, []) for k, fs in packs.items() for f in fs)
        notify = commits is None or (packs != {} and not covered) or m.get("migrations") != []
        # 모듈별 알림을 먼저 — 업그레이드 티켓이 파일마다 어디서 처리됐는지 적게(issue #496)
        settings, applied = (self._pack_settings_tickets(m.get("base") or m["from"], m["to"], m.get("settings"))
                             if notify else ([], {}))
        ticket = self._upgraded_ticket(m, synced, applied) if notify and self._mod(self.cfg["leader"]) else None
        if not ticket and not covered:  # 다 반영한 팩 파일은 module.pack_files_updated로 남았다(issue #419)
            self._pack_files_ticket(synced)
        if commits and (ticket or not notify):  # 비교하지 못했으면 base를 두어 upgrade-check가 다시 알리게 한다
            with self.store.tx():
                self.store.meta_set("upgrade:base", m["to"])
        self.event("engine.upgraded", by=m["by"], installed=m["from"], latest=m["to"], packs=m.get("packs"),
                   commits=commits, backup=m.get("backup"), reinstalled=True, notified=bool(ticket), ticket=ticket,
                   settings_tickets=settings, already_applied=applied)
        return m

    PATCH_MAX = 3000  # 티켓 본문에 싣는 파일 하나의 차이 글자 수

    def _pack_settings_tickets(self, base, to, settings):
        """base..to 사이 코어 팩의 파일(CHARTER.md 밖)이 바뀐 설치 모듈마다 Leader에 반영 여부를 묻는
        마이그레이션 incident(data.kind = "pack_settings") 하나(issue #314). 홈은 팩과 따로 간다 — 엔진은 값을 합치거나 덮어쓰지 않는다.
        홈 파일이 이미 새 팩과 같거나 sync_pack_files가 다음 시작 때 복사할 파일(홈 = 지난번 본 팩)은 묻지 않는다(issue #368).
        옛 팩·홈·새 팩 3방향 비교로 변경이 이미 홈에 들어 있는 파일도 묻지 않는다(issue #399).
        홈만의 변경과 겹치지 않는 팩 변경은 병합해 홈에 쓰고 module.pack_files_updated(merged)만 남긴다(issue #425) —
        설정(agent.toml·module.toml)은 권한·실행을 바꾸니 병합하지 않고 묻는다.
        홈에 사본이 없는 파일(지웠거나 `{packs}/…`로 팩 것을 바로 씀)도 묻지 않는다 — 반영할 사본이 없다(issue #416).
        같은 (모듈, base→to, 파일 목록)은 한 번만 — base만 옮기는 upgrade와 재시작 뒤 upgrade_started가 같은 구간을
        다 넘길 수 있다(issue #437, meta pack_settings:sent:<모듈> = [base, to, 파일 목록, 티켓 ID] — 티켓 ID는
        업그레이드 티켓이 파일마다 "모듈별 알림 <ID>에서 처리"로 적는 데 쓴다, issue #496).
        (보낸 티켓 ID 목록, 이미 반영된 파일 {모듈: [파일]})."""
        if not self._mod(self.cfg["leader"]):
            return [], {}
        frm, to, sent, applied = base[:7], to[:7], [], {}
        for mid, files in (settings or {}).items():
            m = self._mod(f"/{mid}")
            if not m:
                continue
            seen = self.store.meta_get(f"pack_files:{mid}") or {}
            home = lambda f: self._file_hash(os.path.join(m["root"], f))
            files = [f for f in files if home(f["file"]) not in (None, self._file_hash(os.path.join(self.PACKS_DIR, mid, f["file"])))
                     and not (seen and f["file"].split("/")[0] not in self.PACK_FILES_SKIP
                              and home(f["file"]) == seen.get(f["file"]))]  # 새 파일도 sync가 복사(issue #376)
            done, merged = [], []
            for f in files:
                path = os.path.join(m["root"], f["file"])
                text = self._read_text(path)
                out = upgrade_mod.merge3(text, f.get("base"), self._read_text(os.path.join(self.PACKS_DIR, mid, f["file"])))
                if out is not None and out == text:  # 팩 변경이 이미 홈에(issue #399)
                    done.append(f["file"])
                elif out is not None and f["file"] not in upgrade_mod.SETTINGS:  # 겹치지 않으면 병합해 반영(issue #425)
                    with open(path, "w", encoding="utf-8") as fh:
                        fh.write(out)
                    done.append(f["file"])
                    merged.append(f["file"])
            if merged:
                self.event("module.pack_files_updated", module=mid, by="@engine", files=merged, merged=True)
            if done:
                applied[mid] = done
                files = [f for f in files if f["file"] not in done]
            if not files:
                continue
            key = [frm, to, sorted(f["file"] for f in files)]
            if (self.store.meta_get(f"pack_settings:sent:{mid}") or [])[:3] == key:  # 같은 업그레이드를 두 경로가 다 넘김(issue #437)
                continue
            title = f"/{mid} 코어 팩 파일({', '.join(f['file'] for f in files)})이 바뀜 — 홈에 반영할지 판단"
            title = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 1] + "…"
            diffs = "".join(f"### {f['file']}\n```diff\n" + f["patch"][:self.PATCH_MAX]
                            + ("\n… (줄임)" if len(f["patch"]) > self.PATCH_MAX else "") + "\n```\n\n" for f in files)
            body = (f"tf를 `{frm}`에서 `{to}`로 따라가는 사이 코어 팩 `{mid}`의 파일이 바뀌었고, /{mid} 홈의 같은 파일은 새 팩과 달라요. "
                    f"/{mid}의 홈은 설치할 때 팩을 복사한 것이고 엔진은 홈 것만 읽어서, 이 변경은 저절로 들어가지 않아요 — 엔진은 홈을 고치지 않았어요.\n\n"
                    f"## 할 일\n- 아래 차이를 /{mid} 홈의 같은 파일과 견주어 반영할지 정해요.\n"
                    "- 반영하면 기존 절차로: 모듈이 홈에서 고치고(`[run]`·`[gates]`·도구 등), 계약(받는 종류·secrets)이면 승인 뒤 `update-contract`.\n"
                    "- 홈이 일부러 다르게 둔 값이면 그대로 두고 이유를 남겨요.\n\n"
                    f"## 바뀐 것(base `{frm}` → `{to}`)\n" + diffs
                    + (f"## 홈의 `.git`\n{self._home_git_help(m['root'])}\n"
                       if os.path.isdir(os.path.join(m["root"], ".git")) else ""))
            tid = self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                                   {"module": mid, "reason": title, "kind": "pack_settings",
                                    "files": [f["file"] for f in files]},
                                   # 설정·계약이 없으면 서두를 일이 아니다 — 따로 깨우지 않는다(issue #554)
                                   fyi=not any(f["file"].split("/")[0] in self.PACK_FILES_SKIP for f in files))
            with self.store.tx():
                self.store.meta_set(f"pack_settings:sent:{mid}", key + [tid])
            sent.append(tid)
        return sent, applied

    @staticmethod
    def _home_git_help(root):
        """홈에 남은 자기 .git(옛 ST 팩이 만들게 했다)을 누가 어떻게 치우나 — 모듈은 지울 수 없어 사람 몫이다(issue #410).
        엔진은 되돌리기 어려워 지우지 않는다."""
        return (f"이 홈의 `.git`은 모듈이 지울 수 없어요(권한·민감 파일 보호). 사람이 보관한 뒤 지워야 해요:\n"
                f"```\ngit -C {root} bundle create {root}.git-backup.bundle --all\nrm -rf {root}/.git\n```")

    @staticmethod
    def _read_text(path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except (OSError, UnicodeDecodeError):
            return None

    def _upgraded_ticket(self, m, synced=None, applied=None):
        commits, packs, todo = m.get("commits"), m.get("packs"), m.get("migrations")
        frm, to = m["from"][:7], m["to"][:7]
        # 해시는 `## 확인`에만 — 요약 문장을 그대로 옮겨도 글쓰기 기준을 지키게(issue #334)
        title = "tf 업그레이드" + (f"(커밋 {len(commits)}개)" if commits else "") + " — 바뀐 것·이행할 일"
        unknown = "(비교하지 못했어요 — 레포에서 직접 확인해요)\n"
        synced, applied, base = synced or {}, applied or {}, (m.get("base") or m["from"])[:7]

        def pack_line(k, v):
            """파일마다 처리 상태를 붙인다 — 상태가 붙은 파일은 Leader가 improve를 보내지 않는다(issue #496).
            지난 팩에 있었는데 설치된 모듈의 홈에 사본이 없는 파일(모듈이 지움)은 "홈에 없음(모듈이 뺌)" — 반영할 사본이 없다(issue #524).
            이번에 팩에 새로 생긴 파일(compare의 settings에서 base = "")은 sync가 복사하지 않는 것(CHARTER.md·schemas·설정)도
            있어 홈에 없어도 상태를 붙이지 않는다 — 모듈에 전해야 한다."""
            sent = self.store.meta_get(f"pack_settings:sent:{k}") or []
            sent = sent if len(sent) > 3 and sent[:2] == [base, to] else [None, None, [], None]
            new = {f["file"] for f in (m.get("settings") or {}).get(k, []) if f.get("base") == ""}
            mod = self._mod(f"/{k}")
            groups = [(f"모듈별 알림 {sent[3]}에서 처리", [f for f in v if f in sent[2]]),
                      ("이미 홈에 들어 있음", [f for f in v if f in applied.get(k, [])]),
                      ("엔진이 홈에 반영함", [f for f in v if f in synced.get(k, [])]),
                      ("홈에 없음(모듈이 뺌)", [f for f in v if mod and f not in new and not os.path.exists(os.path.join(mod["root"], f))])]
            seen, parts = set(), []
            for label, fs in groups:
                fs = [f for f in fs if f not in seen]
                seen.update(fs)
                parts.append(f"{label} — {', '.join(fs)}" if fs else None)
            rest = [f for f in v if f not in seen]
            return f"- /{k}: " + " · ".join(p for p in [", ".join(rest) if rest else None] + parts if p) + "\n"
        extra = [f"- /{k}: 엔진이 홈에 반영함 — {', '.join(fs)}\n" for k, fs in synced.items() if k not in (packs or {})]
        body = ("엔진이 tf를 새 버전으로 올리고 다시 떴어요. 이 인스턴스가 이행할 일이 있으면 기존 절차로 이행해요"
                " — 엔진은 팩 그대로인 홈 파일(\"엔진이 홈에 반영함\")만 고쳤어요(issue #317).\n\n## 이행할 일(MIGRATIONS.md 새 항목)\n"
                + (unknown if todo is None else "".join(f"- {t}\n" for t in todo) or "없음\n")
                + "\n## 바뀐 코어 팩 파일\n"
                + ((unknown + "".join(extra)) if packs is None
                   else "".join(pack_line(k, v) for k, v in packs.items()) + "".join(extra) or "없음\n")
                + "\n## 커밋\n"
                + (unknown if commits is None else "".join(f"- `{c['sha']}` {c['title']}\n" for c in commits))
                + ("" if commits is not None else "\n비교 시작점(base)은 옮기지 않았어요 — 다음 업그레이드 확인이 다시 비교해요.\n")
                + f"\n## 확인\n- 이전 설치본 `{frm}` · 새 버전 `{to}` · 비교 시작(base) `{(m.get('base') or m['from'])[:7]}`\n")
        return self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                                {"module": "@engine", "reason": title, "kind": "upgraded"},
                                fyi=todo == [])  # 이행할 일이 없으면 알림 — 다음 실행에 함께(issue #258)

    _FAILED_RUN = re.compile(r"^실행 \S+ 실패 — 종료 코드 (-?\d+) · 종류 (\S+)")

    def revive_quota_drops(self):
        """이 코드로 처음 뜰 때 한 번: SDK가 `weekly limit`을 사용량 한도로 보지 않아(종료 코드 1·종류 other) 포기된
        티켓을 todo로 되돌린다(issue #238). 실패로 센 실행이 모두 그 문구여야 대상 — 다른 실패가 섞이면 그대로 둔다.
        새 incident는 만들지 않는다. meta에 표시해 다음 재시작에서는 하지 않는다."""
        key = "revive:weekly_limit"
        if self.store.meta_get(key):
            return []
        revived = []
        with self.lock, self.store.tx() as db:
            for t in db.execute("SELECT id FROM tickets WHERE status='dropped' "
                                "AND result LIKE '실행 %회 실패%'").fetchall():
                notes = [r["text"] for r in db.execute("SELECT text FROM thread WHERE ticket_id=? AND author='@engine' "
                                                       "AND type='error' ORDER BY seq", (t["id"],))]
                fails = [(self._FAILED_RUN.match(x), x) for x in notes if self._FAILED_RUN.match(x)]
                if not fails or not all(m.group(1) == "1" and m.group(2) == "other" and "weekly limit" in x.lower()
                                        for m, x in fails):
                    continue
                db.execute("UPDATE tickets SET status='todo', result=NULL, run_id=NULL, fail_count=0, updated_at=? "
                           "WHERE id=?", (self.clock(), t["id"]))
                self.event("ticket.transition", ticket=t["id"], **{"from": "dropped", "to": "todo"}, by="@engine",
                           reason="usage limit counted as failure")
                self.system_note(t["id"], "사용량 한도(weekly limit)를 실패로 세어 포기했던 것을 엔진 업데이트에서 되돌림"
                                          "(dropped → todo, 실패 횟수 0, issue #238)")
                revived.append(t["id"])
            self.store.meta_set(key, {"at": self.clock(), "tickets": revived})
        if revived:
            self._changed()
        return revived

    def check_schemas(self):
        """엔진 시작 때(업그레이드도 다시 떠서 여기를 지난다) 등록된 모든 모듈의 받는 형식을 본다 — 경고가 있으면
        Leader에 incident 하나(모듈별 목록), 같은 내용이면 다시 보내지 않는다. 내용이 바뀌거나 경고가 없어지면
        열린 앞 incident는 낡았다 — 엔진이 닫는다(issue #206). required를 대신 채우지는 않는다."""
        warns = {m["id"]: w for m in self.store.modules() if (w := self.schema_warnings(m["manifest"]))}
        sig = self._hash(json.dumps(warns, sort_keys=True, ensure_ascii=False)) if warns else None
        if self.store.meta_get("schema_warned") == sig:
            return warns
        with self.store.tx():
            self.store.meta_set("schema_warned", sig)
        for r in self.store.db.execute("SELECT id, data FROM tickets WHERE from_addr='@engine' AND kind='incident' "
                                       "AND status NOT IN ('done','dropped','cancelled')").fetchall():
            if json.loads(r["data"] or "{}").get("kind") == "schema_missing":
                self.cancel("@engine", r["id"], "받는 형식 경고가 바뀌었어요" if warns else "받는 형식 경고가 없어졌어요")
        if not warns:
            return warns
        self.event("engine.schema_warnings", by="@engine", warnings=warns)
        if self._mod(self.cfg["leader"]):
            body = ("엔진이 시작하며 등록된 모듈의 받는 형식(INTERFACE, issue #185)을 봤어요. 아래 모듈은 받는 종류의 형식이 "
                    "스펙으로 적혀 있지 않아요 — 필수 칸을 시스템이 막지 못해요.\n\n"
                    + "".join(f"## /{mid}\n" + "".join(f"- {w}\n" for w in ws) + "\n" for mid, ws in warns.items())
                    + "무엇이 필수인지는 모듈과 정해요: 모듈이 홈의 스키마를 고치고 → Leader가 승인 decision → "
                      "등록 담당이 update_contract로 반영해요.")
            title = f"받는 형식(required)이 안 적힌 모듈 {len(warns)}개 — 계약 보완 필요"
            self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                             {"module": ", ".join(sorted(warns)), "reason": title, "kind": "schema_missing"})
        return warns

    def sync_pack_contracts(self):
        """엔진 시작 때 — 코어 팩에서 바뀐 받는 형식을 엔진이 홈과 등록본에 함께 반영한다(issue #221).
        모듈마다 지난번에 본 팩의 형식(meta pack_contract:<ID>)과 지금 팩을 종류별로 비교해, 팩이 바꾼 종류 가운데
        모듈이 팩을 그대로 따르던 것(등록본 = 지난 팩, 홈 = 등록본, 홈의 스키마 경로 = 팩)만 팩의 스키마 파일을 홈에 복사하고 등록한다.
        종류 추가·빼기·secrets와 모듈이 일부러 다르게 둔 종류는 건드리지 않는다(기존 승인 절차). 처음에는 지금 팩을 기록만 한다.
        반영했으면 Leader에 incident 하나로 알린다."""
        applied = {}
        for m in self.store.modules():
            mid, src = m["id"], os.path.join(self.PACKS_DIR, m["id"])
            try:
                pack, live = mf.load(os.path.join(src, "module.toml")), mf.load(os.path.join(m["root"], "module.toml"))
                ppath, hpath = self._schema_paths(src), self._schema_paths(m["root"])
            except (OSError, mf.ManifestError):
                continue
            now = {k: v for k, v in pack["accepts"].items() if k not in {t["name"] for t in pack["timers"]}}
            base = self.store.meta_get(f"pack_contract:{mid}")
            if base == now:
                continue
            with self.store.tx():
                self.store.meta_set(f"pack_contract:{mid}", now)
            if base is None:
                continue
            reg = m["manifest"]["accepts"]
            kinds = sorted(k for k in now if k in base and k in reg and now[k] != base[k] and reg[k] == base[k]
                           and live["accepts"].get(k) == reg[k] and ppath.get(k) and hpath.get(k) == ppath[k])
            if not kinds:
                continue
            for k in kinds:
                shutil.copy2(os.path.join(src, ppath[k]), os.path.join(m["root"], hpath[k]))
            new = dict(m["manifest"], accepts={**reg, **{k: now[k] for k in kinds}})
            with self.lock, self.store.tx() as db:
                db.execute("UPDATE modules SET manifest=? WHERE id=?", (json.dumps(new, ensure_ascii=False), mid))
            self.event("module.contract_updated", module=mid, by="@engine", approval=None, source="pack",
                       changed=kinds, schema_warnings=self.schema_warnings(new))
            applied[mid] = kinds
        if applied:
            self._changed()
            if self._mod(self.cfg["leader"]):
                title = f"코어 팩에서 바뀐 받는 형식을 모듈 {len(applied)}개에 반영했다"
                body = ("tf의 코어 팩이 받는 형식(스키마)을 바꿨고, 아래 모듈은 그 종류를 팩 그대로 쓰고 있었어요. "
                        "엔진이 팩의 스키마 파일을 홈에 복사하고 등록본도 맞췄어요 — 승인·등록 절차는 필요 없어요(issue #221).\n\n"
                        + "".join(f"- /{mid}: {', '.join(ks)}\n" for mid, ks in applied.items())
                        + "\n모듈이 일부러 다르게 둔 종류, 종류 추가·빼기는 반영하지 않았어요 — 필요하면 기존 절차로 해요.\n")
                self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                                 {"module": ", ".join(applied), "reason": title, "kind": "pack_contract"},
                                 fyi=True)  # 이미 반영했다는 알림(issue #258)
        return applied

    # R&R은 승인 절차, 계약은 sync_pack_contracts, 설정(agent.toml·module.toml)은 pack_settings incident(issue #314)
    PACK_FILES_SKIP = {"CHARTER.md", "schemas", *upgrade_mod.SETTINGS}

    def sync_pack_files(self):
        """엔진 시작 때 — 코어 팩에서 바뀐 계약 밖 파일(MODULE.md·skills·스크립트 등)을 팩 그대로 쓰던 홈에 복사한다(issue #317).
        모듈마다 지난번에 본 팩 파일의 해시(meta pack_files:<ID>)와 지금 팩을 비교해, 팩이 바꾼 파일 가운데 홈 파일이
        지난 팩과 같은 것(모듈이 고치지 않음)만 덮어쓴다. 지난 팩에도 홈에도 없던 새 파일도 복사한다(issue #376).
        CHARTER.md·schemas/·agent.toml·module.toml, 팩에서 빠진 파일, 모듈이 고치거나 지운 파일은 건드리지 않는다(기존 절차).
        처음에는 지금 팩을 기록만 한다. {모듈: [파일]}을 돌려준다."""
        applied = {}
        for m in self.store.modules():
            mid, src = m["id"], os.path.join(self.PACKS_DIR, m["id"])
            if not os.path.isdir(src):
                continue
            now = self._file_hashes(src)
            base = self.store.meta_get(f"pack_files:{mid}")
            if base == now:
                continue
            with self.store.tx():
                self.store.meta_set(f"pack_files:{mid}", now)
            if base is None:
                continue
            files = sorted(f for f, h in now.items() if base.get(f) != h
                           and self._file_hash(os.path.join(m["root"], f)) == base.get(f))  # 새 파일: 둘 다 None
            for f in files:
                os.makedirs(os.path.dirname(os.path.join(m["root"], f)), exist_ok=True)
                shutil.copy2(os.path.join(src, f), os.path.join(m["root"], f))
            if files:
                self.event("module.pack_files_updated", module=mid, by="@engine", files=files)
                applied[mid] = files
        return applied

    @classmethod
    def _file_hashes(cls, root):
        out = {}
        for d, dirs, names in os.walk(root):
            rel = os.path.relpath(d, root)
            dirs[:] = [x for x in dirs if x not in ("__pycache__", ".git") and not (rel == "." and x in cls.PACK_FILES_SKIP)]
            for n in names:
                f = os.path.normpath(os.path.join(rel, n))
                if f not in cls.PACK_FILES_SKIP and not n.endswith(".pyc"):
                    out[f] = cls._file_hash(os.path.join(d, n))
        return out

    @staticmethod
    def _file_hash(path):
        try:
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return None

    def _pack_files_ticket(self, synced):
        """업그레이드 티켓이 없을 때 자동 반영한 팩 파일을 Leader에 알린다(issue #317, 알림)."""
        if not synced or not self._mod(self.cfg["leader"]):
            return None
        title = f"코어 팩에서 바뀐 파일을 모듈 {len(synced)}개 홈에 반영했다"
        body = ("tf의 코어 팩이 아래 파일을 바꿨고, 모듈 홈의 그 파일은 지난 팩 그대로였어요(모듈이 고치지 않음). "
                "엔진이 새 팩 내용으로 덮어썼어요 — 홈에 반영하라는 improve는 필요 없어요(issue #317).\n\n"
                + "".join(f"- /{mid}: {', '.join(fs)}\n" for mid, fs in synced.items())
                + "\n모듈이 고치거나 지운 파일, CHARTER.md·schemas/·agent.toml·module.toml은 반영하지 않았어요 — 필요하면 기존 절차로 해요.\n")
        return self.engine_send("@engine", self.cfg["leader"], "incident", title, body,
                                {"module": ", ".join(synced), "reason": title, "kind": "pack_files"}, fyi=True)

    @staticmethod
    def _schema_paths(root):
        """module.toml의 받는 종류 → 스키마 파일 경로(홈 기준 상대 경로)."""
        with open(os.path.join(root, "module.toml"), "rb") as f:
            raw = tomllib.load(f)
        return {a["kind"]: os.path.normpath(a["schema"]) for a in raw.get("accepts", []) if a.get("kind") and a.get("schema")}

    PACKS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packs")

    @classmethod
    def pack_path(cls, pack):
        """팩 경로 또는 이름 → 팩 디렉터리. 있는 경로면 그 경로, 아니면 tf에 들어 있는 코어 팩 이름(Leader·AU…)으로 찾는다(issue #29)."""
        if os.path.isdir(pack):
            return os.path.abspath(pack)
        bundled = os.path.join(cls.PACKS_DIR, pack)
        if os.sep not in pack and os.path.isfile(os.path.join(bundled, "module.toml")):
            return bundled
        raise TFError(f"팩을 찾지 못했어요: {pack} (경로 또는 코어 팩 이름 {sorted(cls.bundled_packs())})")

    @classmethod
    def bundled_packs(cls):
        if not os.path.isdir(cls.PACKS_DIR):
            return []
        return [n for n in os.listdir(cls.PACKS_DIR) if os.path.isfile(os.path.join(cls.PACKS_DIR, n, "module.toml"))]

    def install(self, pack_dir, force=False):
        """팩(원본 틀)을 .taskforce/homes/<ID>/로 복사해 홈을 만들고 등록한다. pack_dir은 경로 또는 코어 팩 이름.
        홈은 프로젝트 버전 관리 밖이다 — 모듈 내부의 변화는 홈 안에만 남는다(원하면 모듈이 홈에서 자기 git을 쓴다)."""
        src = self.pack_path(pack_dir)
        m = mf.load(os.path.join(src, "module.toml"))
        home = os.path.join(self.dir, "homes", m["id"])
        if os.path.exists(home):
            if not force:
                raise TFError(f"{m['id']}는 이미 설치돼 있어요(홈: {home})")
            shutil.rmtree(home)
            with self.store.tx():  # 새로 설치 = 팩의 R&R을 새 등록본으로
                self.store.meta_set(f"charter:{m['id']}", None)
        shutil.copytree(src, home, ignore=shutil.ignore_patterns(".git", "__pycache__", ".taskforce", "inner"))
        mid = self.register(os.path.join(home, "module.toml"))
        self.event("module.installed", module=mid, pack=src, replaced=force, schema_warnings=self.schema_warnings(m))
        return mid

    @staticmethod
    def schema_warnings(manifest):
        """받는 종류 스키마 경고 — 검사하지 않는 키워드(issue #96) '종류 경로: 키워드'와,
        받는 형식을 스펙으로 적지 않은 종류(issue #185): object 스키마와 required(빈 배열도 됨)가 있어야 한다.
        @timer 전용 종류와 엔진이 기본으로 넣는 improve(스키마 없음)는 빼고 본다."""
        timers = {t["name"] for t in manifest["timers"]}
        out = []
        for kind, s in sorted(manifest["accepts"].items()):
            if kind not in timers and not (kind == "improve" and s is None):
                if not isinstance(s, dict) or s.get("type") != "object":
                    out.append(f"{kind}: 받는 형식을 object 스키마로 적어 주세요(required 포함)")
                elif not isinstance(s.get("required"), list):
                    out.append(f"{kind}: 스키마에 required(필수 칸 목록, 없으면 [])를 적어 주세요")
            out += [f"{kind} {w}" for w in unsupported(s)]
        return out

    # --- 계약 변경(INTERFACE 2절, T-0095·issue #185): 받는 종류 추가·형식 변경은 Leader 승인, 빼기·secrets는 사람 승인 ---
    def contract_diff(self, mid):
        m = self.store.module(mid)
        if not m:
            raise TFError(f"{mid} 모듈이 없어요")
        return self._diff(m["manifest"], mf.load(os.path.join(m["root"], "module.toml")))

    @staticmethod
    def _diff(snap, live):
        ts = {t["name"] for t in snap["timers"]}
        tl = {t["name"] for t in live["timers"]}
        a_s = {k: v for k, v in snap["accepts"].items() if k not in ts}
        a_l = {k: v for k, v in live["accepts"].items() if k not in tl}
        changed = sorted(k for k in set(a_s) & set(a_l) if a_s[k] != a_l[k])
        return {"added": sorted(set(a_l) - set(a_s)), "removed": sorted(set(a_s) - set(a_l)), "changed": changed,
                "relaxed": [k for k in changed if isinstance(a_s[k], dict) and Engine._only_required_dropped(a_s[k], a_l[k])],
                "secrets_changed": live["run"]["secrets"] != snap["run"]["secrets"],
                "meta_changed": [k for k in ("summary", "version") if live[k] != snap[k]],  # 계약 밖 소개 값(issue #140)
                "id_changed": live["id"] != snap["id"], "live": live}

    @staticmethod
    def _contract_need(d):
        """계약 차이에 필요한 승인 — 받는 종류 빼기·secrets면 사람, 그 밖에는(형식 변경 포함) Leader.
        받는 형식은 모듈이 Leader와 협의해 정한다(issue #185, 사람 지시 tftf LEADER-914)."""
        return "human" if (d["removed"] or d["secrets_changed"]) else "leader"

    @staticmethod
    def _only_required_dropped(old, new):
        """새 스키마가 옛 스키마에서 필수 칸(required)만 뺀 것인가(issue #178) — 받던 데이터를 모두 계속 받는다.
        어느 깊이의 required든 줄기만 하면 되고, 그 밖의 값은 모두 같아야 한다."""
        if isinstance(old, dict) and isinstance(new, dict):
            for k in set(old) | set(new):
                o, n = old.get(k), new.get(k)
                if k == "required" and isinstance(o, list) and (n is None or isinstance(n, list)):
                    if not set(n or []) <= set(o):
                        return False
                elif k not in old or k not in new or not Engine._only_required_dropped(o, n):
                    return False
            return True
        if isinstance(old, list) and isinstance(new, list):
            return len(old) == len(new) and all(map(Engine._only_required_dropped, old, new))
        return old == new

    def _check_approval(self, tid, mid, need):
        """승인 티켓 조건: decision · done · data.module에 대상이 있음 · 답한 쪽(need).
        data.module은 모듈 하나, 쉼표 목록("AU, LN") 또는 배열 — 여러 모듈을 한 결정으로 승인할 수 있다(issue #163).
        주소 모양("/AU")도 같은 이름으로 본다(issue #440).
        거절 메시지는 어느 조건이 모자란지와 그 티켓의 실제 값을 적는다(issue #133)."""
        t = self.store.ticket_full(tid) if tid else None
        if not t:
            raise TFError(f"승인 티켓 {tid}가 없어요")
        if t["kind"] != "decision":
            raise TFError(f"{tid}는 {t['kind']} — 승인 티켓은 decision이어야 해요")
        if t["status"] != "done":
            raise TFError(f"{tid}는 {t['status']} 상태 — 승인 티켓은 done 된 decision이어야 해요")
        got = (t["data"] or {}).get("module")
        mods = got.split(",") if isinstance(got, str) else got if isinstance(got, list) else []
        if mid not in [str(m).strip().lstrip("/") for m in mods]:
            raise TFError(f"{tid}의 data.module이 {got or '없음'} — 대상 모듈 {mid}가 들어 있어야 해요"
                          "(모듈 하나, 쉼표 목록 또는 배열)")
        by_up = t["to_addr"] == "@up"            # 사람(층 0) 또는 바깥 층이 결정
        by_leader = t["to_addr"] == self.cfg["leader"]
        if need == "human" and not by_up:
            raise TFError(f"{tid}는 {t['to_addr']}가 답한 decision — 이 변경은 사람 승인(@up으로 올라가 사람이 done 한 decision)이 필요해요")
        if need == "leader" and not (by_up or by_leader):
            raise TFError(f"{tid}는 {t['to_addr']}가 답한 decision — 이 변경은 Leader 승인(Leader가 done 한 decision, 또는 사람 승인)이 필요해요")
        return t

    def update_contract(self, actor, mid, approval):
        """다시 등록 — 등록 담당(DV) 또는 바깥(사람)만. 무엇이 바뀌었는지로 필요한 승인 수준을 기계적으로 정한다.
        summary·version(계약 밖 소개 값)만 바뀌어도 이 길로 반영한다 — Leader 승인(issue #140).
        받는 종류 스키마의 형식 변경도 Leader 승인이다(issue #178·#185) — relaxed는 그중 필수 칸만 뺀(완화) 종류."""
        if actor not in (self.cfg["registrar"], "@outer"):
            raise TFError(f"다시 등록은 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        d = self.contract_diff(mid)
        if d["id_changed"]:
            raise TFError("id는 바꿀 수 없어요 — 새 모듈로 설치하세요")
        if not (d["added"] or d["removed"] or d["changed"] or d["secrets_changed"] or d["meta_changed"]):
            raise TFError("바뀐 계약이 없어요(summary·version도 등록본과 같아요)")
        self._check_approval(approval, mid, self._contract_need(d))
        live = d["live"]
        with self.lock, self.store.tx() as db:
            db.execute("UPDATE modules SET manifest=?, version=? WHERE id=?",
                       (json.dumps(live, ensure_ascii=False), live["version"], mid))
            self.store.meta_set(f"contract_warned:{mid}", None)
        warns = self.schema_warnings(live)
        self.event("module.contract_updated", module=mid, by=actor, approval=approval, schema_warnings=warns,
                   added=d["added"], removed=d["removed"], changed=d["changed"], relaxed=d["relaxed"],
                   secrets_changed=d["secrets_changed"], meta_changed=d["meta_changed"])
        self._changed()
        return {**{k: d[k] for k in ("added", "removed", "changed", "relaxed", "secrets_changed", "meta_changed")},
                "schema_warnings": warns}

    def install_approved(self, actor, pack_dir, approval):
        """새 모듈 설치 — 등록 담당(DV)이 사람 승인(생애주기 D13)을 근거로."""
        if actor not in (self.cfg["registrar"], "@outer"):
            raise TFError(f"설치는 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        mid = mf.load(os.path.join(self.pack_path(pack_dir), "module.toml"))["id"]
        if actor != "@outer":
            self._check_approval(approval, mid, "human")
        return self.install(pack_dir)

    UPGRADE_SKIP = (".git", "__pycache__", ".taskforce", "inner")

    def upgrade_approved(self, actor, pack_dir, approval):
        """설치된 모듈의 코드를 팩의 새 코드로 갱신(issue #26) — 등록 담당(DV) 또는 바깥(사람)만.
        claude를 쓰지 않는 스크립트 모듈은 스스로 코드를 못 고치므로, 승인을 근거로 등록 담당이 넣는 길.
        - 승인: 코드만 바뀌면 Leader 승인. 계약이 바뀌면 update_contract와 같은 규칙(추가·형식 변경=Leader, 빼기·secrets=사람).
        - 팩에 있는 파일만 덮어쓴다. 홈에만 있는 파일(state.json·notes/ 등 실행 중 쌓인 것, 팩에서 빠진 코드)은 남긴다.
        - 등록값(계약·run·timers·version)은 팩의 module.toml로 바꾼다. 멈춤(paused) 상태는 그대로.
        - 지금 떠 있는 실행은 끊지 않는다 — oneshot은 다음 실행부터, daemon은 다시 켜질 때 새 코드로 돈다."""
        if actor not in (self.cfg["registrar"], "@outer"):
            raise TFError(f"갱신은 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        src = self.pack_path(pack_dir)
        live = mf.load(os.path.join(src, "module.toml"))
        mid = live["id"]
        m = self.store.module(mid)
        if not m:
            raise TFError(f"{mid}는 설치돼 있지 않아요 — 새 모듈은 install로")
        home = m["root"]
        d = self._diff(m["manifest"], live)
        contract = bool(d["added"] or d["removed"] or d["changed"] or d["secrets_changed"])
        need = self._contract_need(d)
        if actor != "@outer":
            self._check_approval(approval, mid, need)
        # 팩에 CHARTER.md가 있고 등록본과 다르면 R&R 변경(처음 등록 포함, issue #54) — R&R 승인(data.charter)이 따로 필요
        charter = self._read(os.path.join(src, self.CHARTER))
        charter_changed = bool(charter) and charter != (self.store.meta_get(f"charter:{mid}") or {}).get("text", "")
        if charter_changed and actor != "@outer":
            self._check_charter_approval(approval, mid, charter)
        files = []
        for root, dirs, names in os.walk(src):
            dirs[:] = sorted(x for x in dirs if x not in self.UPGRADE_SKIP)
            for n in sorted(names):
                s = os.path.join(root, n)
                rel = os.path.relpath(s, src)
                t = os.path.join(home, rel)
                with open(s, "rb") as f:
                    new = f.read()
                if os.path.isfile(t):
                    with open(t, "rb") as f:
                        if f.read() == new:
                            continue
                os.makedirs(os.path.dirname(t), exist_ok=True)
                shutil.copy2(s, t)
                files.append(rel)
        if not files and not charter_changed and not d["meta_changed"]:
            raise TFError("팩과 홈의 코드가 같아요 — 바꿀 것이 없어요")
        if charter_changed:
            self._set_charter(mid, charter, actor, approval)
        reg = mf.load(os.path.join(home, "module.toml"))
        with self.lock, self.store.tx() as db:
            db.execute("UPDATE modules SET manifest=?, version=? WHERE id=?",
                       (json.dumps(reg, ensure_ascii=False), reg["version"], mid))
            if reg["timers"] != m["manifest"]["timers"]:
                self._set_timers(db, mid, reg["timers"])
            self.store.meta_set(f"contract_warned:{mid}", None)
        warns = self.schema_warnings(reg)
        self.event("module.upgraded", module=mid, by=actor, approval=approval, version=reg["version"], files=files,
                   added=d["added"], removed=d["removed"], changed=d["changed"], secrets_changed=d["secrets_changed"],
                   schema_warnings=warns)
        self._changed()
        return {"module": mid, "version": reg["version"], "files": files, "contract_changed": contract,
                "charter_changed": charter_changed, "restart_needed": reg["run"]["mode"] == "daemon",
                "schema_warnings": warns}

    def deactivate(self, mid):
        with self.lock, self.store.tx() as db:
            db.execute("UPDATE modules SET active=0 WHERE id=?", (mid,))
            db.execute("DELETE FROM timers WHERE module=?", (mid,))
        self.event("module.deactivated", module=mid)

    def uninstall(self, actor, mid, approval):
        """모듈을 층에서 뺀다(issue #124) — 등록 담당(DV) 또는 바깥(사람)만, 설치와 같은 사람 승인으로.
        타이머를 지우고 목록(directory)에서 빼고, 그 모듈에 남은 티켓은 취소한다 — 기다리던 쪽은 블로커가 풀린다.
        홈은 이력으로 남긴다(같은 ID로 다시 설치하려면 install --force). 도는 실행이 있으면 거절한다."""
        if actor not in (self.cfg["registrar"], "@outer"):
            raise TFError(f"모듈 빼기는 등록 담당({self.cfg['registrar'] or '없음'})만 해요")
        mid = mid.lstrip("/")
        if not self.store.module(mid):
            raise TFError(f"{mid} 모듈이 없어요")
        if "/" + mid in (self.cfg["leader"], self.cfg["registrar"]):
            raise TFError(f"{mid}는 Leader·등록 담당이라 뺄 수 없어요")
        if actor != "@outer":
            self._check_approval(approval, mid, "human")
        if self.store.db.execute("SELECT 1 FROM runs WHERE module=? AND status='running'", (mid,)).fetchone():
            raise TFError(f"{mid}의 실행이 돌고 있어요 — 멈춘(pause) 뒤 실행이 끝나면 다시 하세요")
        reason = f"/{mid} 모듈을 층에서 뺐어요(승인 {approval or '사람'})"
        with self.lock, self.store.tx() as db:
            open_ = db.execute("SELECT * FROM tickets WHERE to_addr=? AND status IN ('todo','doing','paused') ORDER BY id",
                               ("/" + mid,)).fetchall()
            for t in open_:
                self._close(db, t, "cancelled", reason, actor)
        self.deactivate(mid)
        self.event("module.uninstalled", module=mid, by=actor, approval=approval, cancelled=[t["id"] for t in open_])
        self._changed()
        return {"module": mid, "cancelled": [t["id"] for t in open_], "home": self.home(mid)}

    def home(self, mid):
        """모듈 홈 = 등록한 모듈 디렉터리 자체(INTERFACE 2·6절 — command도 홈 기준). 코드·매니페스트·작업 파일이 한곳에."""
        m = self.store.db.execute("SELECT root FROM modules WHERE id=?", (mid,)).fetchone()
        return m["root"] if m else None

    def refresh(self, mid):
        """깨울 때마다 홈의 module.toml을 다시 읽는다.
        내부(run·timers·prefix)는 바로 반영 — 모듈이 자기 실행 방식·내부 구조(중첩 포함)를 스스로 바꿀 수 있다.
        계약(accepts·secrets)은 등록값 유지 — 바꾸려면 다시 등록(사람 승인). 달라졌으면 Leader에 알린다."""
        m = self.store.module(mid)
        snap = m["manifest"]
        self._watch_home_docs(mid, m["root"])  # R&R 등록본과 다른지, 규칙·목표가 바뀌었는지(issue #54)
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
            sig = self._drift_sig(mid, json.dumps([live["accepts"], live["run"]["secrets"], live["id"]],
                                                  sort_keys=True, default=str), "update_contract")
            if self.store.meta_get(f"contract_warned:{mid}") != sig:
                with self.store.tx():
                    self.store.meta_set(f"contract_warned:{mid}", sig)
                self.event("module.contract_drift", module=mid, by="@engine",
                           reason="홈의 module.toml 계약이 등록값과 달라요(다시 등록 전까지 등록값으로 동작)")
                if not sig.startswith("pending:"):
                    self.incident(mid, "홈의 module.toml에서 계약(accepts·secrets·id)이 바뀌었어요 — 다시 등록 전까지 "
                                       "등록된 계약으로 동작해요. 받는 종류 추가는 Leader 승인, 빼기·변경·secrets는 사람 승인 후 "
                                       "등록 담당이 update_contract로 반영해요")
        new = dict(snap)
        new["run"] = dict(live["run"], secrets=snap["run"]["secrets"])
        new["timers"] = live["timers"]
        new["prefix"] = live["prefix"]
        new["accepts"] = {**core(snap["accepts"], snap_timers), **{t: None for t in live_timers}}
        if new != snap:
            with self.lock, self.store.tx() as db:
                db.execute("UPDATE modules SET manifest=? WHERE id=?", (json.dumps(new, ensure_ascii=False), mid))
                if live["timers"] != snap["timers"]:
                    self._set_timers(db, mid, live["timers"])
            self.event("module.refreshed", module=mid, fields=sorted(k for k in new if new[k] != snap.get(k)))
        return new

    def _set_timers(self, db, mid, timers):
        db.execute("DELETE FROM timers WHERE module=?", (mid,))
        for t in timers:
            db.execute("INSERT INTO timers(module,name,every,next_at,cron) VALUES(?,?,?,?,?)",
                       (mid, t["name"], t.get("every") or 0, self._timer_next(t, self.clock()), t.get("cron")))

    @staticmethod
    def _timer_next(t, now):
        """다음 발화 시각 — every는 지금부터 간격 뒤, cron은 지금 이후 처음 맞는 분(지역 시각)."""
        return cron.next_after(t["cron"], now) if t.get("cron") else now + t["every"]

    def directory(self):
        out = []
        for m in self.store.modules():
            d = {"address": "/" + m["id"], "version": m["version"], "summary": m["manifest"]["summary"],
                 "accepts": {k: v for k, v in m["manifest"]["accepts"].items()}, "paused": False,
                 "concurrency": m["manifest"]["run"].get("concurrency", 1)}
            p = self.paused(m["id"])
            if p:
                d.update(paused=True, paused_by=p["by"], paused_reason=p["reason"], paused_at=p["at"])
            b = self.store.meta_get(f"backoff:{m['id']}")
            if b and not b.get("ended") and b["until"] > self.clock():  # 환경 실패로 쉬는 중(issue #48)
                d.update(backoff_until=_now_iso(b["until"]), backoff_attempt=b["attempt"])
            out.append(d)
        if self.cfg["leader"] and self.cfg["layer"] == "/":  # @peer로 보낼 수 있는 다른 인스턴스(issue #505)
            rows = {nodes.instance_of(n["id"]): n for n in nodes.listing(all_=True) if n["id"].endswith(":/")}
            for name in self.cfg["peers"]:
                n = rows.get(name)
                out.append({"address": f"@peer:{name}", "peer": True, "alive": bool(n and n["alive"]),
                            "state": (n.get("state") if n else "없음"),
                            "summary": f"다른 인스턴스 {name}의 Leader — directive만, Leader만 보냄(결과는 기다리지 않음)"})
        return out

    def timers(self, module=None):
        """엔진에 잡힌 타이머와 다음 발화 시각(issue #146) — 읽기만, 누구나."""
        q, args = "SELECT * FROM timers", ()
        if module:
            q, args = q + " WHERE module=?", (module.lstrip("/"),)
        return [{"module": "/" + r["module"], "name": r["name"],
                 **({"cron": r["cron"]} if r["cron"] else {"every": r["every"]}),
                 "next_at": _now_iso(r["next_at"])}
                for r in self.store.db.execute(q + " ORDER BY module, name", args).fetchall()]

    # ------------------------------------------------------------------ 검사 도우미
    def _mod(self, addr):
        if not addr or not addr.startswith("/"):  # 빈 역할(None, issue #331)
            return None
        return self.store.module(addr[1:])

    def _new_ticket_id(self, to_addr):
        """인스턴스 접두어 + 받는 쪽 접두어 + 번호(issue #36·#326): `<instance>.<역할접두어>-<번호>`.
        모듈은 매니페스트 prefix(없으면 ID 대문자), 사람에게 올라가는 것은 UP."""
        if to_addr in ("@up", "@up:AU"):
            prefix = "UP"
        elif to_addr == AWAIT_ADDR:
            prefix = "AW"
        else:
            m = self._mod(to_addr)
            prefix = (m["manifest"].get("prefix") or mf.default_prefix(m["id"])) if m else "T"
        inst = nodes.my_instance(self)
        while True:
            local = self.store.next_ticket_id(prefix)
            tid = f"{inst}.{local}" if inst else local
            if not self.store.ticket(tid):
                return tid

    def _find_ticket(self, tid):
        """저장 ID 또는(점이 없으면) 지금 인스턴스 접두어를 붙인 줄임도 받는다(issue #326).
        접두어 전에 만든 옛 ID는 지금 인스턴스 접두어를 붙여 와도 찾는다(issue #366). 없으면 None."""
        if not isinstance(tid, str):
            return None
        t = self.store.ticket(tid)
        if t:
            return t
        inst = nodes.my_instance(self)
        if "." not in tid:
            return self.store.ticket(f"{inst}.{tid}")
        head, local = tid.split(".", 1)
        return self.store.ticket(local) if head == inst and "." not in local else None

    def _need_ticket(self, tid):
        t = self._find_ticket(tid)
        if not t:
            inst = tid.split(".", 1)[0] if isinstance(tid, str) and "." in tid else None
            if inst and inst != nodes.my_instance(self):
                raise TFError(f"다른 인스턴스({inst})의 티켓이에요 — 여긴 {nodes.my_instance(self)}예요: {tid}")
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
        if isinstance(to, str) and to.startswith("@peer:"):  # 같은 기계의 다른 인스턴스 Leader(issue #505)
            name = to[len("@peer:"):]
            if not self.cfg["leader"] or actor != self.cfg["leader"]:
                raise TFError("@peer는 그 층의 Leader만 보낼 수 있어요")
            if self.cfg["layer"] != "/":
                raise TFError("@peer는 최상위 층의 Leader만 보낼 수 있어요 — 안쪽 층은 @up으로 올리세요")
            if name not in self.cfg["peers"]:
                raise TFError(f"{name!r}는 이 인스턴스 설정 peers에 없어요(peers: {self.cfg['peers']}) — "
                              "사람에게 넘길 일은 @up relay로 보내세요")
            return to
        # Leader가 빈 층(issue #331)은 입구가 없으니 바깥이 받을 모듈에 바로 보낸다
        if actor == "@outer" and self.cfg["leader"] and to != self.cfg["leader"]:
            raise TFError("바깥(사람)은 그 층의 Leader에게만 보낼 수 있어요")
        if not self._mod(to):
            raise TFError(f"받는 주소 {to}가 이 층에 없어요")
        return to

    def _check_kind(self, to, kind, data):
        if to in ("@up", "@up:AU"):
            if kind not in UP_KINDS:
                raise TFError(f"바깥으로는 {UP_KINDS}만 보낼 수 있어요")
            if to == "@up":
                self._check_up_data(kind, data if isinstance(data, dict) else {})
            return
        m = self._mod(to)
        accepts = m["manifest"]["accepts"]
        if kind not in accepts:
            raise TFError(f"{to}는 {kind!r} 종류를 받지 않아요 (받는 종류: {sorted(accepts)})")
        if kind in {t["name"] for t in m["manifest"]["timers"]}:
            raise TFError(f"{kind!r}는 {to}의 정기 일정이라 @timer만 보낼 수 있어요")
        errs = validate(data, accepts[kind], "data")
        if errs:
            raise TFError("data가 스키마에 맞지 않아요: " + "; ".join(errs))

    @staticmethod
    def _check_up_data(kind, data):
        """@up으로 가는 relay·decision 검사(issue #504) — 사람이 고를 것 없는 decision을 막는다."""
        if kind == "relay":
            errs = validate(data, RELAY_SCHEMA, "data")
            if errs:
                raise TFError("relay data가 맞지 않아요 — {\"instance\": 받을 인스턴스, \"text\": 그대로 넘길 지시문}: "
                              + "; ".join(errs))
        elif kind == "decision":
            if data.get("human_task") and data.get("instance"):
                raise TFError("다른 인스턴스로 넘길 일은 decision이 아니라 relay로 보내세요 — "
                              "data {\"instance\": 받을 인스턴스, \"text\": 그대로 넘길 지시문}")
            opts = data.get("options")
            q = data.get("question")
            if not (data.get("human_task") or (isinstance(q, str) and q.strip())
                    or (isinstance(opts, list) and len(opts) >= 2)):
                raise TFError("@up decision에는 사람이 고를 것이 있어야 해요 — data.options(2개 이상)·data.question·"
                              "data.human_task 중 하나를 넣으세요. 알리기만 하면 report, 다른 인스턴스로 넘길 일은 relay예요")

    @staticmethod
    def _check_title(title):
        if not isinstance(title, str) or not title.strip():
            raise TFError("title(한 줄 요약)이 비어 있어요")
        if "\n" in title.strip() or "\r" in title.strip():
            raise TFError("title은 줄바꿈 없는 한 줄이어야 해요")
        if len(title.strip()) > TITLE_MAX:
            raise TFError(f"title은 {TITLE_MAX}자까지예요({len(title.strip())}자)")
        return title.strip()

    @staticmethod
    def _check_body(body):
        if not isinstance(body, str) or not body.strip():
            raise TFError("body(마크다운 본문)가 비어 있어요")
        return body.strip()

    def _envelope(self, kind, title, body, data):
        """봉투의 글(issue #105): title(한 줄) + body(마크다운) + data(기계용 JSON, 받는 쪽 스키마로 검사).
        형식만 본다(원칙 3). body에 JSON 객체를 주거나 title·body를 둘 다 빼면 옛 형식 —
        그 값을 data로 보고 title·body를 data에서 채운다(옛 티켓 옮기기와 같은 규칙)."""
        if isinstance(body, dict) and data is None:
            data, body = body, None
        data = data if data is not None else {}
        if title is None and body is None:
            title, body = legacy_text(kind, data)
        return self._check_title(title), self._check_body(body), data

    # ------------------------------------------------------------------ 보내기
    def send(self, actor, to, kind, body=None, priority=None, blocks=None, refs=None,
             deadline=None, attachments=None, mirror_of=None, run=None, trace=None, _trusted=False,
             title=None, data=None, dedupe=False, fyi=False, close_on_done=False, after=None):
        """dedupe=True(tf send 기본)면 같은 trace·받는 주소·kind·근거·제목의 열린 티켓이 있을 때 새로 만들지 않고
        {"id": 그 티켓, "existing": True}를 돌려준다 — blocks는 그 티켓에 건다(issue #180). 아니면 {"id", "existing": False}.
        dedupe=False면 만든 티켓 ID(문자열).
        fyi=True면 응답이 필요 없는 알림 — 받는 모듈을 깨우지 않고 다음 실행에 함께 넘긴다(issue #258).
        결과를 기다리는 티켓(blocks)은 알림이 아니므로 함께 쓸 수 없다.
        close_on_done=True면 이 티켓이 done일 때 blocks를 그 결과로 닫는다(issue #280, _close).
        after(티켓 ID 목록)는 새 티켓의 블로커로 건다 — 블로커 주인 규칙의 예외는 보낸 쪽이 만들 때 이것뿐이다.
        모두 done이어야 시작하고, 하나라도 dropped·cancelled면 새 티켓을 취소한다(issue #281)."""
        if not _trusted and isinstance(to, str) and to.startswith("@peer:"):
            return self._send_peer(actor, to, kind, title, body, data, priority, refs, attachments, run,
                                   blocks or after or close_on_done or fyi)
        refs = list(refs or [])
        after = list(dict.fromkeys(after or []))
        attachments = list(attachments or [])
        with self.lock:
            try:
                title, body, data = self._envelope(kind, title, body, data)
                if not _trusted:
                    to_addr = self._resolve_to(actor, to)
                    self._check_kind(to_addr, kind, data)
                else:
                    to_addr = to
                if priority is not None and priority not in PRIORITIES:
                    raise TFError(f"priority는 {PRIORITIES} 중 하나예요")
                bt = None
                if fyi and blocks:
                    raise TFError("--fyi(응답이 필요 없는 알림)는 --blocks와 함께 쓸 수 없어요 — 결과를 기다리면 보통 티켓으로 보내세요")
                if close_on_done and not blocks:
                    raise TFError("--close-on-done은 --blocks와 함께 써야 해요 — 닫을 티켓이 없어요")
                if blocks:
                    bt = self._need_ticket(blocks)
                    if self._owner(bt) != actor:
                        raise TFError(f"블로커는 내 티켓에만 걸 수 있어요 ({blocks}의 주인은 {self._owner(bt)})")
                    if bt["status"] in TERMINAL:
                        raise TFError(f"{blocks}는 이미 끝났어요")
                    self._refuse_paused(bt, "블로커 걸기를")
                    self._hold_for_request_note(actor, bt, "블로커 걸기")
                if fyi and after:
                    raise TFError("--fyi(응답이 필요 없는 알림)는 --after와 함께 쓸 수 없어요 — 앞 티켓이 끝나야 시작하는 일은 보통 티켓으로 보내세요")
                resolved_after = []
                for a in after:
                    at = self._need_ticket(a)
                    if at["status"] in ("dropped", "cancelled"):
                        raise TFError(f"{a}는 이미 {at['status']}예요 — 앞 단계가 끝나지 못했으니 --after로 걸 수 없어요")
                    resolved_after.append(at["id"])
                after = resolved_after
                refs = [self._need_ticket(r)["id"] for r in refs]
                self._check_attachments(attachments)
                if not _trusted and kind == "ops" and isinstance(data, dict) \
                        and data.get("action") in ("update_charter", "update_contract") and data.get("approval"):
                    # 승인 전에 보낸 반영 요청은 등록 담당이 받아 봐야 거절된다 — 보내는 자리에서 막는다(issue #362).
                    # 실행 때의 _check_approval은 그대로 — 그 사이 상태가 바뀔 수 있다.
                    at = self._need_ticket(data["approval"])
                    if at["status"] != "done":
                        raise TFError(f"승인 티켓 {at['id']}가 {at['status']} 상태예요 — "
                                      f"decision을 done 한 뒤 {data['action']} ops를 보내세요")
                if not _trusted and kind == "decision":
                    self._check_decision_charter(data, to_addr == "@up")
            except TFError as e:
                self.event("ticket.rejected", **{"from": actor, "to": to, "kind": kind, "reason": str(e)})
                raise
            now = self.clock()
            with self.store.tx() as db:
                if trace:
                    pass  # 연결부가 바깥 trace를 그대로 잇는다
                elif bt:
                    trace = bt["trace"]
                elif after:
                    trace = self.store.ticket(after[0])["trace"]
                elif refs:
                    trace = self.store.ticket(refs[0])["trace"]
                elif run and len(cur := db.execute("SELECT trace FROM tickets WHERE run_id=? AND status='doing'",
                                                   (run,)).fetchall()) == 1:
                    trace = cur[0]["trace"]  # 지금 하고 있는 일에서 나온 티켓은 그 trace를 잇는다
                dup = None
                if dedupe and trace:  # 새 trace면 겹칠 티켓이 없다
                    # 같은 trace·근거로 다른 일을 보내는 일이 잦다 — 제목까지 같아야 같은 일로 본다(issue #304)
                    dup = next((r["id"] for r in db.execute(
                        "SELECT id, data, title FROM tickets WHERE trace=? AND to_addr=? AND kind=? "
                        "AND status NOT IN ('done','dropped','cancelled') ORDER BY created_at",
                        (trace, to_addr, kind))
                        if " ".join((r["title"] or "").split()) == " ".join((title or "").split())
                        and self._same_basis(r, data, refs)), None)
                if dup:
                    if bt and dup != bt["id"] and dup not in self.store.open_blockers(bt["id"]):
                        self._add_blocker(db, bt, dup, close_on_done)
                    else:
                        bt = None
            if dup:
                self.event("ticket.deduped", ticket=dup, **{"from": actor, "to": to_addr}, kind=kind, trace=trace)
                if bt:
                    self.event("ticket.changed", ticket=bt["id"], by=actor, fields={"blocker_added": dup})
                self._changed()
                return {"id": dup, "existing": True}
            with self.store.tx() as db:
                tid = self._new_ticket_id(to_addr)
                if priority is None:
                    priority = bt["priority"] if bt else "P2"
                queue = "backlog" if actor in ("@timer",) or actor == to_addr else "inbox"
                trace = trace or f"{self.cfg['layer']}:{tid}"
                db.execute(
                    "INSERT INTO tickets(id,from_addr,to_addr,queue,kind,priority,status,title,body,data,trace,"
                    "deadline,mirror_of,waiting_since_active,fyi,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, actor, to_addr, queue, kind, priority, "todo", title, body,
                     json.dumps(data, ensure_ascii=False), trace, deadline, mirror_of, self.store.active_seconds(),
                     int(bool(fyi)), now, now))
                for r in refs:
                    db.execute("INSERT INTO refs(ticket_id,ref_id) VALUES(?,?)", (tid, r))
                for h in attachments:
                    db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, h))
                for a in after:
                    at = self.store.ticket(a)
                    if at["status"] == "done":  # 보내는 사이 이미 끝났다 — 결과만 넘기고 바로 시작하게
                        db.execute("INSERT INTO blockers(ticket_id,blocker_id,resolved_at,outcome,after) "
                                   "VALUES(?,?,?,'done',1)", (tid, a, now))
                        self.store.add_log(tid, "blocker_resolved", {
                            "blocker": a, "outcome": "done", "result": at["result"],
                            "attachments": [r["hash"] for r in db.execute(
                                "SELECT hash FROM ticket_attachments WHERE ticket_id=?", (a,))]})
                    else:
                        db.execute("INSERT INTO blockers(ticket_id,blocker_id,after) VALUES(?,?,1)", (tid, a))
                if after:
                    self.system_note(tid, f"{actor}가 앞 티켓 {', '.join(after)} 뒤에 돌도록 걸었어요(--after) — "
                                          "모두 done이면 시작하고, 하나라도 dropped·cancelled면 취소돼요")
                if bt:
                    self._add_blocker(db, bt, tid, close_on_done)
            self.event("ticket.created", ticket=tid, **{"from": actor, "to": to_addr}, kind=kind,
                       priority=priority, trace=trace, **({"fyi": True} if fyi else {}),
                       **({"after": after} if after else {}))
            if bt:
                self.event("ticket.changed", ticket=bt["id"], by=actor, fields={"blocker_added": tid})
        self._changed()
        return {"id": tid, "existing": False} if dedupe else tid

    PEER_TIMEOUT = 30

    def _send_peer(self, actor, to, kind, title, body, data, priority, refs, attachments, run, waits):
        """같은 기계의 다른 인스턴스 Leader에 directive를 바로 넣는다(issue #505). 그 인스턴스의 `cli`로
        `ticket send … --via peer:<나>`를 부른다 — 받는 쪽에는 바깥(@outer)이 보낸 directive로 들어간다.
        보내고 끝이다(결과를 기다리지 않는다). 다른 프로세스를 부르므로 엔진 잠금 밖에서 한다."""
        import tempfile
        try:
            to = self._resolve_to(actor, to)
            name = to[len("@peer:"):]
            if kind != "directive":
                raise TFError("@peer로는 directive만 보낼 수 있어요")
            if waits:
                raise TFError("인스턴스 직통(@peer)은 결과를 기다리지 않아요 — --blocks·--after·--close-on-done·--fyi와 함께 쓸 수 없어요")
            if priority is not None and priority not in PRIORITIES:
                raise TFError(f"priority는 {PRIORITIES} 중 하나예요")
            title, body, _ = self._envelope(kind, title, body, data)
            attachments = list(attachments or [])
            self._check_attachments(attachments)
            n = next((x for x in nodes.listing(all_=True) if x["id"] == f"{name}:/"), None)
            if not n:
                raise TFError(f"노드 목록(nodes.toml)에 인스턴스 {name}이 없어요")
            if not (n.get("cli") and os.path.isfile(n["cli"])) or not os.path.isdir(n.get("path") or ""):
                raise TFError(f"인스턴스 {name}의 path·cli 파일이 없어요(path={n.get('path')!r}, cli={n.get('cli')!r})")
            cur = None
            if run:
                rows = self.store.db.execute("SELECT id FROM tickets WHERE run_id=? AND status='doing'", (run,)).fetchall()
                cur = rows[0]["id"] if len(rows) == 1 else None
            me = nodes.my_instance(self)
            origin = f"> 보낸 곳: {me} {actor}" + (f" ({cur})" if cur else "") + " — 인스턴스 직통(@peer)"
            if refs:
                origin += f" · 참고 티켓: {', '.join(refs)}"
            with tempfile.TemporaryDirectory() as tmp:
                cmd = [n["cli"], "ticket", "send", n["path"], "-", "--title", title,
                       "--via", f"peer:{me}", "--user", f"{actor} {cur}" if cur else actor]
                if priority:
                    cmd += ["--priority", priority]
                for i, ref in enumerate(attachments):  # 원본을 저장 이름 그대로 넘긴다
                    h = ref[7:]
                    row = self.store.db.execute("SELECT name FROM attachments WHERE hash=?", (h,)).fetchone()
                    p = os.path.join(tmp, str(i), (row and row["name"]) or h)
                    os.makedirs(os.path.dirname(p))
                    os.symlink(os.path.join(self.attach_dir, h), p)
                    cmd += ["--attach", p]
                try:
                    pr = subprocess.run(cmd, input=origin + "\n\n" + body, capture_output=True, text=True,
                                        timeout=self.PEER_TIMEOUT)
                except subprocess.TimeoutExpired:
                    raise TFError(f"인스턴스 {name}에 넣는 명령이 {self.PEER_TIMEOUT}초 안에 끝나지 않았어요")
                except OSError as e:
                    raise TFError(f"인스턴스 {name}의 cli를 부르지 못했어요: {e}")
            if pr.returncode != 0:
                try:
                    err = json.loads(pr.stderr.strip().splitlines()[-1])["error"]
                except (ValueError, KeyError, IndexError, TypeError):
                    err = (pr.stderr or pr.stdout).strip()[-500:]
                raise TFError(f"인스턴스 {name}가 받지 않았어요: {err}")
            try:
                got = json.loads(pr.stdout)
                rid = got["id"]
            except (ValueError, KeyError, TypeError):
                raise TFError(f"인스턴스 {name}의 응답을 읽지 못했어요: {pr.stdout.strip()[-300:]}")
        except TFError as e:
            self.event("peer.rejected", **{"from": actor, "to": to, "kind": kind, "reason": str(e)})
            raise
        alive = nodes.alive(n)
        r = {"id": rid, "peer": name, "alive": alive}
        if got.get("notice"):
            r["notice"] = got["notice"]
        elif not alive:
            r["notice"] = f"인스턴스 {name}가 꺼져 있어요 — 켜지면 처리돼요"
        if cur:
            with self.lock, self.store.tx():
                self.system_note(cur, f"{actor}가 다른 인스턴스 {name}의 Leader에 지시를 넘겼어요(@peer): {rid}"
                                      + ("" if alive else " — 꺼져 있어 켜지면 처리돼요"))
        self.event("peer.sent", **{"from": actor, "to": to}, id=rid, alive=alive, ticket=cur)
        return r

    def _unseen_request_note(self, db, t):
        """주인이 마지막으로 꺼낸(todo → doing) 뒤 주인이 아닌 쪽이 쓴 note들 — 그 실행은 그 지시를 못 봤다(issue #294).
        끝내기를 막으며 보여 준 note는 본 것으로 친다(issue #302)."""
        seen = db.execute("SELECT MAX(seq) FROM thread WHERE ticket_id=? AND author='@engine' AND type='system' "
                          "AND (text LIKE '%꺼냄(todo → doing)%' OR text LIKE ?)",
                          (t["id"], SHOWN_NOTE + "%")).fetchone()[0] or 0
        return db.execute("SELECT seq, author, text FROM thread WHERE ticket_id=? AND seq>? AND type='note' AND author<>? "
                          "ORDER BY seq", (t["id"], seen, self._owner(t))).fetchall()

    def _hold_for_request_note(self, actor, t, what):
        """doing인 티켓을 주인이 끝내거나 블로커를 걸 때, 이번 실행이 못 본 요청 쪽 note가 있으면 한 번 막고
        그 전문을 오류로 돌려준다 — 살아 있는 실행이 바로 반영한다(issue #302)."""
        if actor == "@outer" or t["status"] != "doing":
            return
        rows = self._unseen_request_note(self.store.db, t)
        if not rows:
            return
        with self.store.tx():
            self.system_note(t["id"], f"{SHOWN_NOTE}(seq {rows[-1]['seq']}까지) — {what} 전에 한 번 막음")
        notes = "\n\n".join(f"--- seq {r['seq']} · {r['author']} ---\n{r['text']}" for r in rows)
        raise TFError(f"{t['id']}를 꺼낸 뒤 요청 쪽 note가 왔어요 — 읽고 반영한 뒤 다시 {what} 하세요(한 번만 막아요):\n\n{notes}")

    def _add_blocker(self, db, t, blocker_id, close_on_done=False):
        """블로커를 건다. blocker_id가 건너서 사람 결정(@up)을 기다리면 그 경고 문구를 돌려준다(issue #176).
        close_on_done이면 blocker_id가 done일 때 t를 그 결과로 닫는다(issue #280)."""
        already = self._human_wait_path(t["id"])  # 이미 사람 결정을 기다리던 티켓이면 위쪽은 앞서 알렸다
        db.execute("INSERT OR IGNORE INTO blockers(ticket_id,blocker_id) VALUES(?,?)", (t["id"], blocker_id))
        if close_on_done:
            db.execute("UPDATE blockers SET close_on_done=1 WHERE ticket_id=? AND blocker_id=?", (t["id"], blocker_id))
        hp = self._human_wait_path(blocker_id)
        # 블로커 자신이 사람 결정이면(Leader의 escalate 등) 일부러 기다리는 것 — 건너서 기다릴 때만 거는 쪽에 경고
        warning = (f"경고: {' → '.join(hp)} → @up 사람 결정 대기 — 끝남이 아니라 결과물만 필요하면 블로커로 걸지 마세요"
                   if hp and len(hp) > 1 else None)
        if t["status"] == "doing":  # 블로커를 걸면 내려놓는다(INTERFACE 4절)
            # run_id는 남긴다 — 그 실행이 아직 돌면 블로커가 곧 풀려도 새 실행에 넘기지 않는다(READY, issue #289)
            db.execute("UPDATE tickets SET status='todo', updated_at=? WHERE id=?", (self.clock(), t["id"]))
            self.event("ticket.transition", ticket=t["id"], **{"from": "doing", "to": "todo"}, by="@engine",
                       reason="blocker")
            self.system_note(t["id"], f"블로커 {blocker_id}가 걸려 내려놓음(doing → todo) — 그 티켓이 끝나면 다시 와요"
                             + (f"\n{warning}" if warning else ""))
        else:
            self.system_note(t["id"], f"블로커 {blocker_id}가 걸림" + (f"\n{warning}" if warning else ""))
        if hp and not already:  # 이 블로커로 t가 사람 결정 뒤에 섰다 — t를 기다리던 티켓들에 알린다
            for w, path in self._waiters(t["id"]):
                self.system_note(w, f"기다리는 블로커가 사람 결정 뒤에 섰어요: {' → '.join(path + hp)} → @up — "
                                    "끝남이 아니라 결과물만 필요했다면 블로커를 풀고(tf unblock) 따로 받으세요")
                self.event("blocker.human_wait", ticket=w, path=path + hp)
        return warning

    def _human_wait_path(self, start):
        """start부터 풀리지 않은 블로커를 따라(자기 자신 포함) 열린 @up·@up:AU 티켓에 닿으면 그 경로(issue #176)."""
        prev, queue = {start: None}, [start]
        while queue:
            cur = queue.pop(0)
            c = self.store.ticket(cur)
            if c and c["to_addr"] in ("@up", "@up:AU") and c["status"] not in TERMINAL:
                path = []
                while cur is not None:
                    path.append(cur)
                    cur = prev[cur]
                return path[::-1]
            for nxt in self.store.open_blockers(cur):
                if nxt not in prev:
                    prev[nxt] = cur
                    queue.append(nxt)
        return None

    def _waiters(self, tid):
        """tid를 (건너서도) 기다리는 열린 티켓과 그 경로 [w, …, tid] — tid 자신은 빼고."""
        prev, queue, out = {tid: None}, [tid], []
        while queue:
            cur = queue.pop(0)
            for r in self.store.db.execute(
                    "SELECT ticket_id FROM blockers WHERE blocker_id=? AND resolved_at IS NULL", (cur,)).fetchall():
                w = r["ticket_id"]
                if w not in prev:
                    prev[w] = cur
                    queue.append(w)
                    path, x = [], w
                    while x is not None:
                        path.append(x)
                        x = prev[x]
                    out.append((w, path))
        return out

    # ------------------------------------------------------------------ 진행 스레드 (issue #46)
    def _thread(self, tid, author, type_, text, notify=False, attachments=()):
        """스레드에 한 항목. notify면 ticket.note 사건(작성자·종류·첫 줄만 — 전문은 저장소에서 읽는다)."""
        text = text if len(text) <= NOTE_MAX else text[:NOTE_MAX - 1] + "…"
        seq = self.store.add_thread(tid, author, type_, text, attachments)
        if notify:
            first = next((x.strip() for x in text.splitlines() if x.strip()), "")
            self.event("ticket.note", ticket=tid, thread_seq=seq, author=author, note_type=type_,
                       first_line=first if len(first) <= 120 else first[:119] + "…")
        return seq

    def system_note(self, tid, text):
        """엔진이 붙이는 기록(실행 시작·끝, 상태 전이, 블로커, 기한) — 관찰 기록에 이미 같은 사건이 나가므로 ticket.note는 내지 않는다."""
        return self._thread(tid, "@engine", "system", text)

    def error_note(self, tid, text):
        """엔진이 붙이는 실행 실패 기록 — 새 정보라 ticket.note로도 알린다."""
        return self._thread(tid, "@engine", "error", text, notify=True)

    def note(self, actor, tid, text, attachments=None):
        """진행 스레드에 글을 이어 쓴다 — 그 티켓의 주인·보낸 쪽(사람은 어느 티켓이든). 여러 줄 가능, 최대 4000자.
        끝난 티켓에도 쓸 수 있다(뒷정리·회고). 한 번 쓴 항목은 고치거나 지울 수 없다.
        주인이 아닌 쪽이 쓰면 done·dropped는 todo로 다시 열고, 블로커를 기다리는 todo는 한 번 깨운다(issue #302).
        attachments(sha256: 참조)는 그 글에 붙는다 — 티켓 전체 첨부와는 따로(issue #292)."""
        text = (text or "").strip()
        if not text:
            raise TFError("note 내용이 비어 있어요")
        if len(text) > NOTE_MAX:
            raise TFError(f"note는 {NOTE_MAX}자까지예요({len(text)}자)")
        attachments = list(attachments or [])
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            if actor != "@outer" and actor not in (self._owner(t), t["from_addr"]):
                raise TFError(f"{tid}의 스레드는 주인({self._owner(t)})과 보낸 쪽({t['from_addr']})만 쓸 수 있어요")
            self._check_attachments(attachments)
            wake = actor != self._owner(t) and self._owner(t) != "@outer"  # 요청 쪽 note는 주인이 놓치지 않게(issue #302)
            with self.store.tx() as db:
                seq = self._thread(tid, actor, "note", text, notify=True, attachments=attachments)
                if wake and t["status"] in ("done", "dropped") and not t["superseded_by"]:
                    db.execute("UPDATE tickets SET status='todo', run_id=NULL, updated_at=? WHERE id=?", (self.clock(), tid))
                    self.store.add_log(tid, "reopened_by_note", {"seq": seq, "by": actor, "from": t["status"]})
                    self.system_note(tid, f"{actor}의 note(seq {seq})로 다시 엶({t['status']} → todo)")
                    self.event("ticket.transition", ticket=tid, **{"from": t["status"], "to": "todo"}, by=actor,
                               reason="note")
                elif wake and t["status"] == "todo" and self.store.open_blockers(tid) and not t["wake_once"]:
                    db.execute("UPDATE tickets SET wake_once=1 WHERE id=?", (tid,))
                    self.system_note(tid, f"{actor}의 note(seq {seq})로 한 번 깨워요 — 블로커는 그대로")
                else:
                    wake = False
        if wake:
            self._changed()
        return {"id": tid, "seq": seq}

    def run_logs(self, actor, rid):
        """실행 로그 전문(stdout·stderr) — 그 실행의 모듈·Leader·AU·사람만. 아주 길면 끝부분만(LOG_MAX)."""
        r = self.store.db.execute("SELECT id, module, status, exit_code FROM runs WHERE id=?", (rid,)).fetchone()
        if not r:
            raise TFError(f"{rid} 실행이 없어요")
        if actor not in ("/" + r["module"], self.cfg["leader"], self.cfg["auditor"], "@outer"):
            raise TFError(f"{rid}의 로그는 그 실행의 모듈(/{r['module']})·Leader·AU만 볼 수 있어요")
        out = {"run": r["id"], "module": r["module"], "status": r["status"], "exit_code": r["exit_code"],
               "truncated": False}
        for k, name in (("out", "stdout"), ("err", "stderr")):
            p = os.path.join(self.dir, "runs", f"{r['id']}.{k}")
            data = b""
            if os.path.exists(p):
                with open(p, "rb") as f:
                    f.seek(0, os.SEEK_END)
                    size = f.tell()
                    f.seek(max(0, size - LOG_MAX))
                    data = f.read()
                out["truncated"] = out["truncated"] or size > LOG_MAX
            out[name] = data.decode("utf-8", "replace")
        return out

    # ------------------------------------------------------------------ 꺼내기·끝내기
    def take(self, actor, tid, run_id=None, gate=False):
        """gate = 쉬는 중 사전 확인만 돌리려고 엔진이 쥐여 주는 것(issue #464) — claude 실행이 아니라서 스레드에
        실행 시작("todo → doing")으로 적지 않는다(다음 실행이 보는 errors의 기준이 밀리지 않게)."""
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_owner(actor, t)
            if t["status"] != "todo":
                raise TFError(f"{tid}는 {t['status']} 상태라 꺼낼 수 없어요")
            if self.store.open_blockers(tid) and not t["wake_once"]:
                raise TFError(f"{tid}는 블로커가 남아 있어요: {self.store.open_blockers(tid)}")
            now = self.clock()
            with self.store.tx() as db:
                db.execute("UPDATE tickets SET status='doing', run_id=?, wake_once=0, started_at=COALESCE(started_at,?), "
                           "updated_at=? WHERE id=?", (run_id, now, now, tid))
                self.system_note(tid, f"{actor}가 쉬는 중이라 사전 확인(게이트)만 돌림 — 실행 {run_id}" if gate else
                                 f"{actor}가 꺼냄(todo → doing)" + (f" — 실행 {run_id} 시작" if run_id else ""))
            if run_id:
                self._run_tickets.setdefault(run_id, []).append(f"{tid} {t['kind']}")
            self.event("ticket.transition", ticket=tid, **{"from": "todo", "to": "doing"}, by=actor, run=run_id)
        return self._with_related(self.store.ticket_full(tid))

    def claim(self, actor, run_id=None):
        """next + take를 한 번에(issue #52) — 같은 모듈의 실행 여럿이 동시에 불러도 한 티켓은 한 실행만 쥔다.
        꺼낼 것이 없으면 None."""
        with self.lock:
            while (t := self.next(actor)) and self._close_if_settled(t):
                pass
            return self.take(actor, t["id"], run_id=run_id) if t else None

    def _close_if_settled(self, t):
        """실행 직전에 홈이 이미 새 팩과 같은 팩 차이 incident면 claude 없이 닫고 True(issue #406) —
        claim과 claim_fyi가 같이 쓴다(issue #554)."""
        if not self._pack_settings_settled(t):
            return False
        with self.store.tx() as db:
            self._close(db, t, "done", "홈이 이미 새 팩과 같아요 — 꺼내기 직전에 엔진이 확인하고 닫았어요"
                        f"({', '.join(self._ticket_data(t)['files'])})", "@engine")
        self._changed()
        return True

    @staticmethod
    def _ticket_data(t):
        d = t.get("data")
        return (json.loads(d) if isinstance(d, str) else d) or {}

    def _pack_settings_settled(self, t):
        """팩 차이 incident(data.kind = "pack_settings")가 가리킨 파일이 지금 모두 홈 = 새 팩인가(issue #406).
        만들 때 보는 확인(#368·#399) 뒤에 같은 업그레이드의 이행 티켓이 홈을 고쳐 두는 경우를 잡는다."""
        if t["kind"] != "incident" or t["from_addr"] != "@engine":
            return False
        d = self._ticket_data(t)
        m = self._mod(f"/{d.get('module')}") if d.get("kind") == "pack_settings" and d.get("files") else None
        return bool(m) and all(self._file_hash(os.path.join(m["root"], f)) ==
                               self._file_hash(os.path.join(self.PACKS_DIR, d["module"], f)) for f in d["files"])

    def progress(self, actor, tid, text):
        """지금 하는 일 한 줄(issue #37) — 주인만, doing일 때만. 값마다 log에 progress로 쌓아 이력을 남긴다.
        끝나면(_close) 비운다 — 마지막 값은 log에 남아 있다."""
        text = (text or "").strip()
        if not text or "\n" in text or "\r" in text:
            raise TFError("progress는 줄바꿈 없는 한 줄이어야 해요")
        if len(text) > PROGRESS_MAX:
            raise TFError(f"progress는 {PROGRESS_MAX}자까지예요({len(text)}자)")
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_owner(actor, t)
            self._refuse_paused(t, "progress를")
            if t["status"] != "doing":
                hint = (" — 블로커를 걸면 todo로 내려가요. 기다리는 이유는 블로커를 걸기 전에 progress로 쓰거나 note로 남기세요"
                        if t["status"] == "todo" and self.store.open_blockers(tid) else "")  # issue #95
                raise TFError(f"{tid}는 {t['status']} 상태라 progress를 쓸 수 없어요(doing일 때만){hint}")
            now = self.clock()
            with self.store.tx() as db:
                db.execute("UPDATE tickets SET progress=?, progress_at=? WHERE id=?", (text, now, tid))
                self.store.add_log(tid, "progress", {"text": text})
                self._thread(tid, actor, "progress", text)  # ticket.progress가 따로 나가므로 ticket.note는 내지 않는다
            self.event("ticket.progress", ticket=tid, by=actor)  # 내용은 싣지 않는다(DATA 3절) — 저장소에서 읽는다
        return {"id": tid, "progress": text, "progress_at": now}

    def done(self, actor, tid, result="", attachments=None):
        return self._finish(actor, tid, "done", result, attachments)

    def drop(self, actor, tid, reason=""):
        return self._finish(actor, tid, "dropped", reason, None)

    def _finish(self, actor, tid, status, result, attachments):
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_owner(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 {t['status']}예요")
            self._refuse_paused(t, "끝내기를")
            if status == "done" and t["status"] != "doing" and actor != "@outer":
                raise TFError(f"{tid}를 먼저 take 해야 done할 수 있어요")
            # 결과는 사람이 읽는 칸 — 모듈은 비워 끝낼 수 없다(issue #185). 바깥(사람·바깥 층 거울)은 그대로 둔다
            if actor != "@outer" and not (isinstance(result, str) and result.strip()):
                raise TFError("결과가 비어 있어요 — 첫 줄에 한 문장 요약을 적어 주세요"
                              if status == "done" else "drop 이유가 비어 있어요 — 왜 못 하는지 적어 주세요")
            self._check_attachments(attachments or [])
            self._hold_for_request_note(actor, t, "done" if status == "done" else "drop")
            with self.store.tx() as db:
                for h in attachments or []:
                    db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, h))
                self._close(db, t, status, result, actor)
        self._changed()
        return self.store.ticket_full(tid)

    def _close(self, db, t, status, result, by, superseded_by=None):
        """끝난 티켓 처리 — 기다리던 티켓의 블로커 해소 + 결과 복사, refs 전제 변경 알림(INTERFACE 4·4-2절)."""
        now = self.clock()
        db.execute("UPDATE tickets SET status=?, result=?, run_id=NULL, superseded_by=?, progress=NULL, progress_at=NULL, "
                   "updated_at=? WHERE id=?", (status, result, superseded_by, now, t["id"]))
        self.event("ticket.transition", ticket=t["id"], **{"from": t["status"], "to": status}, by=by)
        # 전문은 result 칸에 있으니 스레드에는 앞부분만(issue #97)
        short = result if not result or len(result) <= 200 else result[:200] + "…"
        self.system_note(t["id"], f"{by}가 끝냄({t['status']} → {status})" + (f": {short}" if short else ""))
        atts = [r["hash"] for r in db.execute("SELECT hash FROM ticket_attachments WHERE ticket_id=?", (t["id"],))]
        rows = db.execute("SELECT ticket_id, after FROM blockers WHERE blocker_id=? AND resolved_at IS NULL",
                          (t["id"],)).fetchall()
        waiters = [r["ticket_id"] for r in rows]
        for w in waiters:
            db.execute("UPDATE blockers SET resolved_at=?, outcome=? WHERE ticket_id=? AND blocker_id=?",
                       (now, status, w, t["id"]))
            self.store.add_log(w, "blocker_resolved", {"blocker": t["id"], "outcome": status, "result": result,
                                                       "attachments": atts})
            db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (now, w))
            self.system_note(w, f"블로커 {t['id']}가 끝남({status}) — 결과는 log의 blocker_resolved")
            self.event("blocker.resolved", ticket=w, blocker=t["id"], outcome=status)
            self._notify_closed_waiter(db, w, t, status, result, atts)
        if status == "done":  # 표시한 블로커가 done이고 남은 블로커가 없으면 깨우지 않고 그 결과로 닫는다(issue #280)
            for w in waiters:
                wt = self.store.ticket(w)
                if (wt["status"] in TERMINAL or not db.execute(
                        "SELECT 1 FROM blockers WHERE ticket_id=? AND blocker_id=? AND close_on_done=1", (w, t["id"])).fetchone()
                        or db.execute("SELECT 1 FROM blockers WHERE ticket_id=? AND resolved_at IS NULL", (w,)).fetchone()):
                    continue
                if self._unseen_request_note(db, wt):  # 지시가 바뀌었으니 결과를 그대로 답으로 쓰지 않는다(issue #294)
                    self.system_note(w, "꺼낸 뒤 요청 쪽 note가 있어 close-on-done으로 닫지 않고 깨움")
                    continue
                for h in atts:
                    db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (w, h))
                self._close(db, wt, "done", f"{t['id']} 결과:\n{result or ''}", "@engine")
                self._notify_closed_waiter(db, w, t, status, result, atts, auto=True)
        if status in ("dropped", "cancelled"):
            # 앞 단계가 끝나지 못했으니 --after로 건 뒤 티켓은 돌리지 않는다 — 취소가 그 티켓을 기다리던
            # 보낸 쪽 티켓을 깨운다(뒤 티켓의 뒤 티켓도 차례로 취소, issue #281)
            for r in rows:
                wt = self.store.ticket(r["ticket_id"])
                if r["after"] and wt["status"] == "todo":  # 이미 돌고 있으면 주인이 blocker_resolved를 보고 정한다
                    self._close(db, wt, "cancelled",
                                f"앞 티켓 {t['id']}가 {status}로 끝나 시작하지 않음" + (f": {short}" if short else ""),
                                "@engine")
            for r in db.execute("SELECT ticket_id FROM refs WHERE ref_id=?", (t["id"],)).fetchall():
                rt = self.store.ticket(r["ticket_id"])
                if rt and rt["status"] not in TERMINAL:
                    self.store.add_log(rt["id"], "premise_changed",
                                       {"ref": t["id"], "change": status, "superseded_by": superseded_by})
                    self.system_note(rt["id"], f"참고 티켓 {t['id']}가 {status}됨 — 전제가 바뀌었을 수 있어요"
                                     + (f"(대체: {superseded_by})" if superseded_by else ""))
                    self.event("ticket.changed", ticket=rt["id"], by="@engine", fields={"premise_changed": t["id"]})

    def _notify_closed_waiter(self, db, w, r, status, result, atts, auto=False):
        """기다리던 티켓 w가 이미 닫혀 있거나(issue #514) 방금 R의 결과로 자동으로 닫혔으면(auto, issue #537)
        R의 결과를 읽을 실행이 없다 — w의 주인 모듈에 알림(fyi) 티켓을 하나 보낸다. "회신 티켓이 따로 없다"(INTERFACE 3-1)의 유일한 예외다. w와 같은 종류·data로,
        log에 blocker_resolved를 실어 모듈이 블로커가 풀려 다시 온 티켓처럼 읽게 한다([gates]도 건너뛴다)."""
        wt = self.store.ticket(w)
        owner = self._owner(wt)
        if wt["status"] not in TERMINAL or not self._mod(owner):
            return
        if auto:
            title = f"{w}가 블로커 {r['id']} 결과로 자동으로 닫힘"
            why = (f"`{w}`가 기다리던 블로커 `{r['id']}`가 끝나, 엔진이 깨우지 않고 그 결과로 `{w}`를 닫았어요"
                   "(close-on-done). 결과에 남은 판정·할 일을 놓치지 않게 이 알림으로 보내요(issue #537).")
        else:
            title = f"닫힌 {w}로 결과가 돌아옴 — 블로커 {r['id']} {status}"
            why = (f"`{w}`({wt['status']})가 기다리던 블로커 `{r['id']}`가 뒤늦게 끝났어요({status}). "
                   f"`{w}`는 이미 닫혀 있어 결과를 받을 곳이 없어 엔진이 이 알림으로 보내요(issue #514).")
        body = (f"{why}\n\n"
                f"- 닫힌 티켓: `{w}` — {wt['title'] or ''}\n- 블로커: `{r['id']}` — {r['title'] or ''}\n\n"
                f"## {r['id']} 결과\n{result or '(비어 있음)'}\n\n"
                "결과에 이어서 할 일이 있으면 처리하고, 없으면 그대로 done 하세요.")
        tid = self.send("@engine", owner, wt["kind"], body, refs=[w, r["id"]], attachments=atts,
                        title=title[:80],
                        data=json.loads(wt["data"] or "{}"), _trusted=True, fyi=True)
        self.store.add_log(tid, "blocker_resolved", {"blocker": r["id"], "outcome": status, "result": result,
                                                     "attachments": atts, "closed_waiter": w})

    # ------------------------------------------------------------------ 블로커
    def block(self, actor, tid, blocker, close_on_done=False):
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_owner(actor, t)
            b = self._need_ticket(blocker)
            blocker = b["id"]  # 저장된 그대로(issue #326)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            if b["status"] in TERMINAL:
                raise TFError(f"{blocker}는 이미 끝나서 블로커로 걸 수 없어요")
            self._refuse_paused(t, "블로커 걸기를")
            if path := self._blocker_path(blocker, tid):  # 잠금 안에서 검사 — 동시에 서로 걸어도 늦은 쪽이 거절된다
                raise TFError(f"거절: 고리가 생김 {' → '.join([tid] + path)} — 서로 기다리면 둘 다 다시 돌지 않아요")
            self._hold_for_request_note(actor, t, "블로커 걸기")
            with self.store.tx() as db:
                warning = self._add_blocker(db, t, blocker, close_on_done)
            self.event("ticket.changed", ticket=tid, by=actor, fields={"blocker_added": blocker})
        out = self.store.ticket_full(tid)
        if warning:  # 막지 않고 알린다 — 사람 결정을 정말 기다려야 할 때도 있다(issue #176)
            out["warning"] = warning
        return out

    def await_(self, actor, tid, command, group=None, timeout=None, then=None, cwd=None):
        """tf await(issue #330) — 긴 비LLM 명령을 내장 스크립트 워커(@await)에게 맡기고 tid를 그 블로커로 쉬게 한다.
        새 장치가 아니라 "@await에게 가는 티켓 + 블로커"의 줄임이다 — 시간 제한·재시작 뒤 lost → todo·runs/ 로그를 그대로 쓴다.
        명령은 모듈 홈 안(cwd)에서 돈다. 엔진은 실행만 하고, 해석·판단은 깨어난 모듈이 한다."""
        if not actor.startswith("/"):
            raise TFError("tf await는 모듈만 쓸 수 있어요")
        if not (isinstance(command, list) and command and all(isinstance(x, str) and x for x in command)):
            raise TFError("tf await에 돌릴 명령이 없어요 — `tf await <티켓> -- <명령…>`")
        if _calls_tf(command):
            raise TFError("tf await 명령 안에서는 tf를 못 써요(토큰이 없어 계속 실패해요) — "
                          "티켓을 기다리려면 `tf block <id> <blocker>`(issue #374)")
        if group is not None and not (isinstance(group, str) and group.strip()):
            raise TFError("--group 이름이 비어 있어요")
        try:
            secs = mf.parse_duration(timeout if timeout is not None else AWAIT_TIMEOUT)
        except mf.ManifestError as ex:
            raise TFError(f"--timeout: {ex}") from None
        if secs <= 0:
            raise TFError("--timeout은 0보다 커야 해요")
        t = self._need_ticket(tid)
        self._check_owner(actor, t)
        if t["status"] != "doing":
            raise TFError(f"{t['id']}는 {t['status']} 상태예요 — 지금 하고 있는(doing) 티켓만 await로 쉴 수 있어요")
        home = os.path.realpath(self.home(actor[1:]))
        cwd = os.path.realpath(cwd or home)
        if os.path.commonpath([home, cwd]) != home or not os.path.isdir(cwd):
            raise TFError(f"tf await는 모듈 홈 안에서만 돌려요(받은 작업 폴더: {cwd})")
        shown = " ".join(command)
        data = {"command": command, "cwd": cwd, "module": actor[1:], "group": group, "timeout": secs,
                "then": (then or "").strip() or None}
        body = (f"{actor}가 {t['id']}를 쉬게 하고 맡긴 명령이에요. 끝나면 결과를 {t['id']}에 돌려주고 깨워요.\n\n"
                f"```\n{shown}\n```\n\n- 작업 폴더: `{cwd}`\n- 그룹: {group or '(없음)'} · 제한 시간: {secs:g}초")
        title = f"await: {shown}"
        if len(title) > TITLE_MAX:
            title = title[:TITLE_MAX - 1] + "…"
        return self.send(actor, AWAIT_ADDR, "await", title=title, body=body, data=data, blocks=t["id"], _trusted=True)

    def _blocker_path(self, start, goal):
        """start가 풀리지 않은 블로커를 따라(직접이든 건너서든) goal을 기다리면 그 경로 [start, …, goal](issue #168)."""
        prev, queue = {start: None}, [start]
        while queue:
            cur = queue.pop(0)
            if cur == goal:
                path = []
                while cur is not None:
                    path.append(cur)
                    cur = prev[cur]
                return path[::-1]
            for nxt in self.store.open_blockers(cur):
                if nxt not in prev:
                    prev[nxt] = cur
                    queue.append(nxt)
        return None

    def unblock(self, actor, tid, blocker):
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_owner(actor, t)
            blocker = self._find_ticket(blocker)["id"] if self._find_ticket(blocker) else blocker
            with self.store.tx() as db:
                db.execute("DELETE FROM blockers WHERE ticket_id=? AND blocker_id=? AND resolved_at IS NULL", (tid, blocker))
            self.event("ticket.changed", ticket=tid, by=actor, fields={"blocker_removed": blocker})
        self._changed()
        return self.store.ticket_full(tid)

    # ------------------------------------------------------------------ 멈추기·고치기·다시 진행 (INTERFACE 4-3, issue #384)
    def _check_sender_or_above(self, actor, t):
        """pause·edit·resume — 보낸 쪽과 그 위(그 층 Leader·바깥)."""
        if actor not in (t["from_addr"], self.cfg["leader"], "@outer"):
            raise TFError(f"{t['id']}은 보낸 쪽({t['from_addr']})이나 그 위(Leader·사람)만 멈추고 고칠 수 있어요")

    def _refuse_paused(self, t, what):
        """멈춘 티켓은 주인의 실행이 다음 tf 호출에서 멈추는 자리(안전한 지점)다 — 진행하는 호출을 거절한다."""
        if t["status"] == "paused":
            raise TFError(f"{t['id']}는 보낸 쪽이 멈췄어요(paused) — {what} 하지 말고, 지금까지 한 일을 tf note로 남긴 뒤 "
                          "이 실행을 끝내세요. 다시 진행(resume)되면 고친 지시로 다시 와요")

    def _sub_tickets(self, tid, status):
        """tid가 (건너서도) 기다리는 열린 하위 티켓 중 status인 것 — 블로커이고 기다리는 쪽 주인이 보낸 모듈 티켓."""
        out, seen, queue = [], {tid}, [tid]
        while queue:
            cur = self.store.ticket(queue.pop(0))
            for b in self.store.open_blockers(cur["id"]):
                bt = self.store.ticket(b)
                if b in seen or not bt or not bt["to_addr"].startswith("/") or bt["from_addr"] != self._owner(cur):
                    continue
                seen.add(b)
                queue.append(b)
                if bt["status"] in status:
                    out.append(bt)
        return out

    def pause_ticket(self, actor, tid, reason=""):
        """티켓과 그 하위 티켓을 멈춘다(todo·doing → paused). 도는 실행은 끊지 않는다 — 그 실행이 다음에
        이 티켓으로 진행하는 tf 호출(progress·done·drop·블로커 걸기)을 거절해 그 자리에서 멈추게 한다."""
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_sender_or_above(actor, t)
            if t["status"] not in ("todo", "doing"):
                raise TFError(f"{tid}는 {t['status']} 상태라 멈출 수 없어요(todo·doing만)")
            subs = self._sub_tickets(tid, ("todo", "doing"))
            with self.store.tx() as db:
                for x in [t] + subs:
                    db.execute("UPDATE tickets SET status='paused', run_id=NULL, progress=NULL, progress_at=NULL, "
                               "updated_at=? WHERE id=?", (self.clock(), x["id"]))
                    parent = None if x is t else tid
                    self.store.add_log(x["id"], "paused", {"by": actor, "reason": reason or None, "parent": parent})
                    self.system_note(x["id"], f"{actor}가 멈춤({x['status']} → paused)"
                                     + (f" — {tid}와 함께" if parent else "") + (f": {reason}" if reason else ""))
                    self.event("ticket.transition", ticket=x["id"], **{"from": x["status"], "to": "paused"}, by=actor,
                               reason="pause")
        return {**self.store.ticket_full(tid), "paused_sub_tickets": [x["id"] for x in subs]}

    def resume_ticket(self, actor, tid, reason=""):
        """paused → todo. 하위 티켓은 멈춘 채 둔다 — 주인이 고친 지시와 견줘 edit·cancel·resume 한다.
        그래서 멈춘 하위 티켓(블로커)이 남아 있어도 주인을 한 번 깨운다."""
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_sender_or_above(actor, t)
            if t["status"] != "paused":
                raise TFError(f"{tid}는 멈춰 있지 않아요({t['status']})")
            subs = [x["id"] for x in self._sub_tickets(tid, ("paused",))]
            with self.store.tx() as db:
                db.execute("UPDATE tickets SET status='todo', run_id=NULL, wake_once=?, updated_at=? WHERE id=?",
                           (1 if self.store.open_blockers(tid) else 0, self.clock(), tid))
                self.store.add_log(tid, "resumed", {"by": actor, "reason": reason or None, "paused_sub_tickets": subs})
                self.system_note(tid, f"{actor}가 다시 진행(paused → todo)" + (f": {reason}" if reason else "")
                                 + (f"\n멈춘 하위 티켓: {', '.join(subs)} — 고친 지시와 맞는지 보고 "
                                    "tf ticket edit 뒤 tf ticket resume(필요 없으면 tf cancel) 하세요" if subs else ""))
                self.event("ticket.transition", ticket=tid, **{"from": "paused", "to": "todo"}, by=actor, reason="resume")
        self._changed()
        return {**self.store.ticket_full(tid), "paused_sub_tickets": subs}

    def edit(self, actor, tid, body=None, priority=None, deadline=None, refs=None, attachments=None,
             title=None, data=None):
        """todo·paused인 티켓을 고친다 — doing이면 먼저 pause(issue #384, 옛 amend 대신).
        refs·attachments는 준 목록으로 통째로 바꾼다(issue #94). title·body·data는 준 것만 바꾼다
        (body에 JSON 객체를 주면 옛 형식 — data로 본다). 고치기 전 값은 log(edited)와 스레드에 남긴다."""
        if isinstance(body, dict) and data is None:
            data, body = body, None
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_sender_or_above(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            if t["status"] == "doing":
                raise TFError(f"{tid}는 지금 하고 있어요(doing) — 먼저 tf ticket pause {tid} 로 멈춘 뒤 고치세요")
            title = self._check_title(title) if title is not None else None
            body = self._check_body(body) if body is not None else None
            fields = {k: v for k, v in (("title", title), ("body", body), ("data", data), ("priority", priority),
                                        ("deadline", deadline), ("refs", refs), ("attachments", attachments))
                      if v is not None}
            if priority is not None and priority not in PRIORITIES:
                raise TFError(f"priority는 {PRIORITIES} 중 하나예요")
            if refs is not None:
                refs = [self._need_ticket(r)["id"] for r in refs]
            self._check_attachments(attachments or [])
            if data is not None and t["to_addr"].startswith("/"):
                self._check_kind(t["to_addr"], t["kind"], data)
            if not fields:
                raise TFError("고칠 칸이 없어요 — --title·--body·--data·--priority 등을 주세요")
            old = self.store.ticket_full(tid)
            before = {k: old[k] for k in fields if k not in ("refs", "attachments")}
            before.update({k: (old[k] if k == "refs" else [h["hash"] for h in old[k]])
                           for k in fields if k in ("refs", "attachments")})
            with self.store.tx() as db:
                for k, v in (("title", title), ("body", body)):
                    if v is not None:
                        db.execute(f"UPDATE tickets SET {k}=? WHERE id=?", (v, tid))
                if data is not None:
                    db.execute("UPDATE tickets SET data=? WHERE id=?", (json.dumps(data, ensure_ascii=False), tid))
                if priority is not None:
                    db.execute("UPDATE tickets SET priority=? WHERE id=?", (priority, tid))
                if deadline is not None:
                    db.execute("UPDATE tickets SET deadline=?, deadline_noted=0 WHERE id=?", (deadline, tid))
                if refs is not None:
                    db.execute("DELETE FROM refs WHERE ticket_id=?", (tid,))
                    for r in refs:
                        db.execute("INSERT INTO refs(ticket_id,ref_id) VALUES(?,?)", (tid, r))
                if attachments is not None:
                    db.execute("DELETE FROM ticket_attachments WHERE ticket_id=?", (tid,))
                    for h in attachments:
                        db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, h))
                db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (self.clock(), tid))
                self.store.add_log(tid, "edited", {"by": actor, "fields": sorted(fields), "before": before})
                shown = "\n".join(f"- {k}: {json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v}"
                                  for k, v in before.items())
                self.system_note(tid, f"{actor}가 고침({', '.join(sorted(fields))}) — 고치기 전:\n{shown}")
            self.event("ticket.changed", ticket=tid, by=actor, fields=sorted(fields))
        return self.store.ticket_full(tid)

    def cancel(self, actor, tid, reason=""):
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_sender_or_leader(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            with self.store.tx() as db:
                if t["status"] == "doing":  # 강제로 끊지 않는다 — 주인에게 요청으로
                    self.store.add_log(tid, "cancel_request", {"by": actor, "reason": reason})
                    self.system_note(tid, f"{actor}가 취소를 요청함" + (f": {reason}" if reason else ""))
                    self.event("ticket.changed", ticket=tid, by=actor, fields={"cancel_request": reason})
                else:
                    self._close(db, t, "cancelled", reason, actor)
        self._changed()
        return self.store.ticket_full(tid)

    def supersede(self, actor, tid, kind=None, body=None, to=None, priority=None, title=None, data=None):
        """새 티켓의 title·body·data는 준 것만 바꾸고 나머지는 옛 티켓 그대로(body에 JSON 객체를 주면 옛 형식 — data로 본다)."""
        if isinstance(body, dict) and data is None:
            data, body = body, None
        with self.lock:
            t = self._need_ticket(tid)
            tid = t["id"]  # 저장된 그대로(접두어 없는 줄임으로 왔어도, issue #326)
            self._check_sender_or_leader(actor, t)
            if t["status"] in TERMINAL:
                raise TFError(f"{tid}는 이미 끝났어요")
            sender = t["from_addr"]
            new = self.send(sender if actor == self.cfg["leader"] and sender.startswith("/") else actor,
                            to or t["to_addr"], kind or t["kind"], body if body is not None else t["body"],
                            title=title if title is not None else t["title"],
                            data=data if data is not None else json.loads(t["data"]),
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
        found = self._find_ticket(tid)
        t = self.store.ticket_full(found["id"]) if found else None
        if not t:
            raise TFError(f"{tid} 티켓이 없어요")
        # librarian(ST)은 여기 읽기만 — 쓰기·observe·첨부는 열지 않는다(issue #559)
        parties = {t["from_addr"], self._owner(t), self.cfg["leader"], self.cfg["auditor"], self.cfg["librarian"]}
        if actor not in parties and actor != "@outer" and not self._refd_by_mine(actor, t["id"]):
            raise TFError(f"{tid}를 볼 수 없어요(보낸 쪽·주인·Leader·AU·ST, 그 티켓을 refs로 받은 쪽만)")
        return self._with_related(t)

    def _refd_by_mine(self, actor, tid):
        """actor가 받은(주인인) 티켓의 refs에 tid가 있나 — 붙은 근거는 받는 쪽이 읽기 전용으로 연다(issue #343)."""
        rows = self.store.db.execute(
            "SELECT t.to_addr FROM refs r JOIN tickets t ON t.id=r.ticket_id WHERE r.ref_id=?", (tid,)).fetchall()
        return any(self._owner({"to_addr": r["to_addr"]}) == actor for r in rows)

    def _with_related(self, t):
        """같은 일로 이어진 열린 티켓(issue #306) — 같은 trace이거나 같은 tf issue 번호(data.issue 또는 title의 `issue #N`).
        진행 중인 수정과 겹치는 일을 내지 않게 보여 준다. 볼 권한이 없는 티켓도 있으니 내용(body)은 넣지 않는다."""
        mine = _issue_numbers(t["data"], t["title"])
        rows = self.store.db.execute(
            "SELECT id, from_addr, to_addr, kind, title, status, trace, data FROM tickets "
            "WHERE status NOT IN ('done','dropped','cancelled') AND id<>? ORDER BY created_at", (t["id"],)).fetchall()
        t["related"] = [{k: r[k] for k in ("id", "from_addr", "to_addr", "kind", "title", "status")} for r in rows
                        if (t["trace"] and r["trace"] == t["trace"]) or mine & _issue_numbers(json.loads(r["data"]), r["title"])]
        return t

    def similar(self, actor, tid):
        """tid와 같은 trace·받는 주소·kind로 앞서 나가 아직 열려 있거나 최근(SIMILAR_WINDOW 안) 끝난 티켓(issue #174).
        같은 모듈을 동시에 여럿 돌리면 같은 일을 두 번 보낼 수 있어 tf send가 경고로 보여 준다 — 막지는 않는다.
        same_basis = data.approval이 같거나 refs가 겹친다."""
        t = self.get(actor, tid)
        rows = self.store.db.execute(
            "SELECT id, status, from_addr, data, updated_at FROM tickets WHERE trace=? AND to_addr=? AND kind=? "
            "AND id<>? AND (status NOT IN ('done','dropped','cancelled') OR updated_at>=?) ORDER BY created_at",
            (t["trace"], t["to_addr"], t["kind"], t["id"], self.clock() - SIMILAR_WINDOW)).fetchall()
        return [{"id": r["id"], "status": r["status"], "from": r["from_addr"],
                 "same_basis": self._same_basis(r, t["data"], t["refs"])} for r in rows]

    def _same_basis(self, row, data, refs):
        """row 티켓이 data·refs와 같은 근거인가 — data.approval이 같거나 refs가 겹친다(issue #174·#180)."""
        approval = json.loads(row["data"]).get("approval")
        theirs = {x["ref_id"] for x in self.store.db.execute("SELECT ref_id FROM refs WHERE ticket_id=?", (row["id"],))}
        return bool(approval and approval == data.get("approval")) or bool(theirs & set(refs))

    def queue(self, actor, which="all"):
        q = ("SELECT id, from_addr, kind, priority, status, queue, title, created_at FROM tickets "
             "WHERE status IN ('todo','doing','paused')")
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

    # 꺼낼 수 있는 티켓(next·work_count·work_queue가 같이 쓴다): 블로커가 남았으면 건너뛰고, 알림(fyi)은 그 모듈의
    # 가장 오래된 알림이 fyi_wait를 넘겼을 때 그것 하나만 — 나머지 알림은 그 실행이 claim_fyi로 함께 가져간다(issue #258)
    READY = ("t.to_addr=? AND t.status='todo' AND "
             "(t.wake_once=1 OR NOT EXISTS (SELECT 1 FROM blockers b WHERE b.ticket_id=t.id AND b.resolved_at IS NULL)) "
             "AND (t.run_id IS NULL OR NOT EXISTS (SELECT 1 FROM runs r WHERE r.id=t.run_id AND r.status='running')) "
             "AND (t.fyi=0 OR (t.created_at<=? AND t.id=(SELECT f.id FROM tickets f WHERE f.to_addr=t.to_addr "
             "AND f.status='todo' AND f.fyi=1 ORDER BY f.created_at, f.id LIMIT 1)))")
    READY_ORDER = " ORDER BY t.priority, (t.started_at IS NULL), (t.queue='backlog'), t.created_at"

    def _ready_args(self, addr):
        return (addr, self.clock() - self.cfg["fyi_wait"])

    def next(self, actor):
        """꺼내는 순서(INTERFACE 3-1): 블로커 남은 건 건너뜀 → 우선순위 → 이미 시작한 일 → inbox → backlog → 오래된 것.
        알림(fyi)은 오래 쌓였을 때만(READY)."""
        row = self.store.db.execute("SELECT t.id FROM tickets t WHERE " + self.READY + self.READY_ORDER + " LIMIT 1",
                                    self._ready_args(actor)).fetchone()
        return self.store.ticket_full(row["id"]) if row else None

    def claim_fyi(self, actor, run_id=None):
        """쌓인 알림(fyi) 티켓을 모두 이번 실행으로 꺼낸다(issue #258) — 다른 티켓으로 깨어난 실행이 함께 처리하게.
        블로커가 남은 것은 건너뛴다. 오래된 순서의 티켓 보기 목록."""
        with self.lock:
            ids = [r["id"] for r in self.store.db.execute(
                "SELECT t.id FROM tickets t WHERE t.to_addr=? AND t.status='todo' AND t.fyi=1 AND "
                "(t.wake_once=1 OR NOT EXISTS (SELECT 1 FROM blockers b WHERE b.ticket_id=t.id AND b.resolved_at IS NULL)) "
                "ORDER BY t.created_at, t.id", (actor,))]
            return [self.take(actor, tid, run_id=run_id) for tid in ids
                    if not self._close_if_settled(self.store.ticket_full(tid))]

    def _check_observer(self, actor):
        """관찰 기록(observe·flow_stats·usage_report)을 읽을 수 있는 주소 — Leader·AU·AR(설계 근거로 읽기만, issue #396)·사람."""
        if actor not in (self.cfg["leader"], self.cfg["auditor"], self.cfg["architect"], "@outer"):
            raise TFError("관찰 기록은 그 층의 Leader·AU·AR만 볼 수 있어요")

    def observe(self, actor, since=None, limit=200, type_prefix=None):
        """관찰 기록 읽기 — 그 층의 Leader·AU·AR만(INTERFACE 9절). 내용(body·result)은 원래 기록에 없다."""
        self._check_observer(actor)
        out, since = [], _iso_ts(since, "--since") if since else None
        if not os.path.exists(self.events_path):
            return out
        with open(self.events_path, encoding="utf-8") as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if since is not None and _ev_ts(ev) < since:
                    continue
                if type_prefix and not ev.get("type", "").startswith(type_prefix):
                    continue
                out.append(ev)
        return out[-int(limit):]

    def flow_stats(self, actor, since=None, until=None):
        """흐름 지표(issue #179) — 관찰 기록을 받는 쪽·종류별로 집계한다. 권한은 observe와 같다.
        기간(since ≤ at < until) 안에 만들어진 티켓만 센다. 시간은 분.
        대기 = 생성 → 첫 꺼냄(todo → doing) · 처리 = 생성 → 끝(done·dropped·cancelled)
        · run_min = doing에 머문 시간의 합 · rewakes = 두 번째부터의 꺼냄(블로커 해소·재시도)
        · outcomes = 끝난 상태와 실패한 실행 수 · rejected = 보내기 거절(ticket.rejected)의 이유별 수
        · usage = 기간 안에 끝난 실행(run.ended)의 토큰·비용·턴 합, 실패한 실행 몫은 usage.failed(issue #195).
          실행은 처리한 첫 티켓(summary.handled)의 받는 쪽·종류로, 티켓이 없으면 (모듈, None)으로 묶는다.
        · prompt_chars = 모듈별 시스템 프롬프트 글자 수(summary.prompt_chars)의 기간 첫 값·마지막 값 — 홈 글이 자라는지 AU가 본다(issue #205).
        · sizes = 기간과 상관없이 지금의 글 크기(text_sizes, issue #342)."""
        self._check_observer(actor)
        groups, tickets, prompts = {}, {}, {}

        def grp(to, kind):
            to = to if to.startswith(("/", "@")) else "/" + to
            return groups.setdefault((to, kind), {
                "to": to, "kind": kind, "received": 0, "open": 0, "wait": [], "lead": [], "run_sec": 0.0,
                "rewakes": 0, "outcomes": {}, "rejected": {}, "usage": usage_zero()})

        def usage_zero():
            return {"runs": 0, **dict.fromkeys(USAGE_KEYS, 0), "failed": {"runs": 0, "cost_usd": 0}}

        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

        def add_usage(ev):
            s = ev.get("summary") if isinstance(ev.get("summary"), dict) else {}
            u = s.get("usage") if isinstance(s.get("usage"), dict) else {}
            h = s.get("handled")
            tid = h[0] if isinstance(h, list) and h and isinstance(h[0], str) else None
            if tid in tickets:
                g = tickets[tid]["g"]
            elif tid and (t := self.store.ticket(tid)):  # 기간 전에 만들어진 티켓
                g = grp(t["to_addr"], t["kind"])
            else:
                g = grp(str(ev.get("module")), None)
            g["usage"]["runs"] += 1
            for k in USAGE_KEYS:
                g["usage"][k] += num(u.get(k))
            if ev.get("exit_code") != 0:
                g["usage"]["failed"]["runs"] += 1
                g["usage"]["failed"]["cost_usd"] += num(u.get("cost_usd"))
            if num(s.get("prompt_chars")):
                p = prompts.setdefault("/" + str(ev.get("module")), {"first": s["prompt_chars"]})
                p["last"] = s["prompt_chars"]

        def ts(at):
            return datetime.datetime.strptime(at, "%Y-%m-%dT%H:%M:%S%z").timestamp()

        end = _iso_ts(until, "--until") if until else None
        for ev in self.observe(actor, since, limit=10 ** 9):
            if end is not None and _ev_ts(ev) >= end:
                continue
            typ = ev.get("type")
            if typ == "ticket.rejected":
                g = grp(str(ev.get("to")), ev.get("kind"))
                g["rejected"][ev.get("reason", "")] = g["rejected"].get(ev.get("reason", ""), 0) + 1
            elif typ == "run.ended":
                add_usage(ev)
            elif typ == "ticket.created":
                g = grp(ev["to"], ev["kind"])
                g["received"] += 1
                tickets[ev["ticket"]] = {"g": g, "at": ts(ev["at"]), "starts": 0, "doing": None, "end": False}
            elif typ == "ticket.transition" and ev.get("ticket") in tickets:
                t, now = tickets[ev["ticket"]], ts(ev["at"])
                g = t["g"]
                if t["doing"] is not None and ev.get("from") == "doing":
                    g["run_sec"] += now - t["doing"]
                    t["doing"] = None
                if ev.get("to") == "doing":
                    if t["starts"] == 0:
                        g["wait"].append(now - t["at"])
                    else:
                        g["rewakes"] += 1
                    t["starts"] += 1
                    t["doing"] = now
                elif ev.get("to") in TERMINAL:
                    g["lead"].append(now - t["at"])
                    g["outcomes"][ev["to"]] = g["outcomes"].get(ev["to"], 0) + 1
                    t["end"] = True
                elif ev.get("reason") in ("run failed", "run tempfail"):
                    g["outcomes"]["run_failed"] = g["outcomes"].get("run_failed", 0) + 1
        for t in tickets.values():
            t["g"]["open"] += not t["end"]

        def pct(xs, p):
            xs = sorted(xs)
            return round(xs[max(0, -(-len(xs) * p // 100) - 1)] / 60, 1) if xs else None

        total = usage_zero()
        out = []
        for g in groups.values():
            wait, lead, run_sec = g.pop("wait"), g.pop("lead"), g.pop("run_sec")
            u = g["usage"]
            for k in ("runs", *USAGE_KEYS):
                total[k] += u[k]
            for k in ("runs", "cost_usd"):
                total["failed"][k] += u["failed"][k]
            u["cost_usd"], u["failed"]["cost_usd"] = round(u["cost_usd"], 4), round(u["failed"]["cost_usd"], 4)
            out.append({**g, "wait_min": {"p50": pct(wait, 50), "p90": pct(wait, 90), "n": len(wait)},
                        "lead_min": {"p50": pct(lead, 50), "p90": pct(lead, 90), "n": len(lead)},
                        "run_min": round(run_sec / 60, 1)})
        out.sort(key=lambda g: (-g["run_min"], -g["received"], g["to"], str(g["kind"])))
        return {"since": since, "until": until,
                "total": {"received": sum(g["received"] for g in out),
                          "run_min": round(sum(g["run_min"] for g in out), 1),
                          "rejected": sum(sum(g["rejected"].values()) for g in out),
                          "usage": {**total, "cost_usd": round(total["cost_usd"], 4),
                                    "failed": {"runs": total["failed"]["runs"],
                                               "cost_usd": round(total["failed"]["cost_usd"], 4)}}},
                "prompt_chars": dict(sorted(prompts.items())), "sizes": self.text_sizes(), "groups": out}

    def usage_report(self, actor, since=None, until=None, limit=200):
        """티켓별 사용량(issue #255) — 기간(since ≤ at < until) 안에 끝난 실행(run.ended)의 usage를 처리한 첫 티켓
        (summary.handled)별로 합한다. 티켓이 없는 실행은 (모듈, ticket = null)로. 권한은 observe와 같다.
        tickets는 비용이 큰 순서로 limit개, total은 전체 합과 도구별 합(usage.tools)·가장 큰 도구 결과·backend(에이전트 CLI)별 합."""
        self._check_observer(actor)

        def num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

        def zero():
            return {"runs": 0, "failed_runs": 0, **dict.fromkeys(USAGE_KEYS, 0), "tools": {}}

        def add(g, u, failed):
            g["runs"] += 1
            g["failed_runs"] += failed
            for k in USAGE_KEYS:
                g[k] += num(u.get(k))
            for name, t in (u.get("tools") if isinstance(u.get("tools"), dict) else {}).items():
                if isinstance(t, dict):
                    s = g["tools"].setdefault(name, {"calls": 0, "added_tokens": 0})
                    s["calls"] += num(t.get("calls"))
                    s["added_tokens"] += num(t.get("added_tokens"))

        groups, total, largest, backends = {}, zero(), [], {}
        end = _iso_ts(until, "--until") if until else None
        for ev in self.observe(actor, since, limit=10 ** 9, type_prefix="run.ended"):
            if end is not None and _ev_ts(ev) >= end:
                continue
            s = ev.get("summary") if isinstance(ev.get("summary"), dict) else {}
            u = s.get("usage") if isinstance(s.get("usage"), dict) else {}
            h = s.get("handled")
            tid = h[0] if isinstance(h, list) and h and isinstance(h[0], str) else None
            key = tid or "/" + str(ev.get("module"))
            if key not in groups:
                t = self.store.ticket(tid) if tid else None
                groups[key] = {"ticket": tid if t else None, "to": t["to_addr"] if t else "/" + str(ev.get("module")),
                               "kind": t["kind"] if t else None, "title": t["title"] if t else None,
                               "trace": t["trace"] if t else None, **zero()}
            g = groups[key]
            failed = ev.get("exit_code") != 0
            add(g, u, failed)
            add(total, u, failed)
            b = s.get("backend") or u.get("agent") or "claude"  # 어느 에이전트 CLI가 썼나(issue #320) — 옛 요약은 claude
            add(backends.setdefault(str(b), zero()), u, failed)
            for r in u.get("largest_results") if isinstance(u.get("largest_results"), list) else []:
                if isinstance(r, dict):
                    largest.append({**r, "ticket": tid})

        def tidy(g):
            g["cost_usd"] = round(g["cost_usd"], 4)
            g["tools"] = dict(sorted(g["tools"].items(), key=lambda kv: (-kv[1]["added_tokens"], -kv[1]["calls"], kv[0])))
            return g

        out = sorted((tidy(g) for g in groups.values()), key=lambda g: (-g["cost_usd"], -g["turns"], str(g["ticket"])))
        largest.sort(key=lambda r: -num(r.get("chars")))
        return {"since": since, "until": until, "total": {**tidy(total), "tickets": len(out), "largest_results": largest[:10],
                                                          "backends": {k: tidy(v) for k, v in sorted(backends.items())}},
                "tickets": out[:int(limit)]}

    def has_work(self, mid):
        return self.next("/" + mid) is not None

    def work_count(self, mid):
        """꺼낼 수 있는 티켓 수(next와 같은 조건) — 동시 실행 수만큼 깨울 때 일 없는 실행을 만들지 않으려고(issue #52)."""
        return self.store.db.execute("SELECT COUNT(*) FROM tickets t WHERE " + self.READY,
                                     self._ready_args("/" + mid)).fetchone()[0]

    def work_queue(self, mid):
        """꺼낼 티켓의 (우선순위, 만든 시각, id) 목록, next와 같은 조건·순서 — 디스패치가 모듈 사이에서 칸을 나눌 때 본다(issue #247)."""
        return [tuple(r) for r in self.store.db.execute(
            "SELECT t.priority, t.created_at, t.id FROM tickets t WHERE " + self.READY + self.READY_ORDER,
            self._ready_args("/" + mid))]

    # ------------------------------------------------------------------ 첨부 (⑧)
    def attach_put(self, actor, data, name=None, mime=None):
        h = hashlib.sha256(data).hexdigest()
        p = os.path.join(self.attach_dir, h)
        new = not os.path.exists(p)
        if new:
            with open(p + ".tmp", "wb") as f:
                f.write(data)
            os.replace(p + ".tmp", p)
            os.chmod(p, 0o444)
        name = os.path.basename(name or "") or None  # 경로가 아니라 파일 이름만(issue #143)
        mime = mime or (mimetypes.guess_type(name)[0] if name else None)
        with self.lock, self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO attachments(hash,size,mime,created_by,created_at,name) VALUES(?,?,?,?,?,?)",
                       (h, len(data), mime, actor, self.clock(), name))
        self.event("attachment.stored", ref="sha256:" + h, size=len(data), by=actor, new=new)
        return "sha256:" + h

    def share(self, actor, ref, name=None):
        """첨부를 config의 share 명령으로 공유하고 링크를 돌려준다(issue #102) — 사람에게 가는 보고서용.
        명령이 없으면 url은 None. 명령에는 첨부 사본(shared/<해시 앞 12자>/<name>)의 경로를 넘긴다
        — 첨부 참조만 받아서, 모듈이 홈 밖의 아무 파일이나 공유하지 못하게 한다."""
        self._check_attachments([ref])
        if not self.cfg["share"]:
            return {"ref": ref, "url": None}
        h = ref[7:]
        d = os.path.join(self.dir, "shared", h[:12])
        path = os.path.join(d, os.path.basename(name or "") or h[:12])
        if not os.path.exists(path):
            os.makedirs(d, exist_ok=True)
            shutil.copyfile(os.path.join(self.attach_dir, h), path)
        try:
            r = subprocess.run(self.cfg["share"] + [path], cwd=self.project, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise TFError(f"공유 명령을 실행하지 못했어요: {ex}")
        url = next((x.strip() for x in r.stdout.splitlines() if x.strip()), "")
        if r.returncode != 0 or not url:
            raise TFError(f"공유 명령이 실패했어요(종료 코드 {r.returncode}): {r.stderr.strip()[-300:]}")
        self.event("attachment.shared", ref=ref, by=actor, url=url)
        return {"ref": ref, "url": url}

    def _check_attachments(self, refs):
        """첨부 참조는 attach_put이 준 `sha256:<64자 hex>`만 — 경로 같은 다른 값이 hash 칸에 들어가지 않게(issue #93)."""
        for ref in refs:
            h = ref[7:] if isinstance(ref, str) and ref.startswith("sha256:") else ""
            if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
                raise TFError(f"첨부 참조 {ref!r}는 sha256:<해시> 형식이 아니에요(파일은 tf attach로 먼저 올리세요)")
            if not os.path.exists(os.path.join(self.attach_dir, h)):
                raise TFError(f"첨부 {ref}가 없어요")

    def attach_get(self, actor, ref):
        with open(self._attach_path(actor, ref), "rb") as f:
            return f.read()

    def attach_info(self, actor, ref):
        """첨부의 이름·크기·MIME과 저장 파일 경로(읽기 전용) — 사람 창구가 내용을 꺼낼 때(issue #143).
        볼 수 있는 쪽은 attach_get과 같다."""
        p = self._attach_path(actor, ref)
        r = self.store.db.execute("SELECT size, mime, name FROM attachments WHERE hash=?", (os.path.basename(p),)).fetchone()
        r = dict(r) if r else {"size": os.path.getsize(p), "mime": None, "name": None}
        return {"ref": "sha256:" + os.path.basename(p), **r, "path": p}

    def _attach_path(self, actor, ref):
        h = str(ref).split(":", 1)[-1]
        if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):  # 첨부 폴더 밖 경로를 막는다
            raise TFError(f"첨부 참조 {ref!r}는 sha256:<해시> 형식이 아니에요")
        ok = actor in ("@outer", self.cfg["leader"])
        if not ok:
            ok = self.store.db.execute(
                "SELECT 1 FROM (SELECT ticket_id, hash FROM ticket_attachments UNION ALL "
                "SELECT ticket_id, hash FROM thread_attachments) a JOIN tickets t ON t.id=a.ticket_id "
                "WHERE a.hash IN (?,?) AND (t.from_addr=? OR t.to_addr=?) LIMIT 1", (h, ref, actor, actor)).fetchone()
        if not ok:
            ok = self.store.db.execute(
                "SELECT 1 FROM log l JOIN tickets t ON t.id=l.ticket_id WHERE t.to_addr=? AND l.data LIKE ? LIMIT 1",
                (actor, f"%{h}%")).fetchone()
        if not ok:
            raise TFError("이 첨부를 볼 수 없어요(실린 티켓의 양쪽과 결과를 받은 쪽만)")
        if not os.path.exists(os.path.join(self.attach_dir, h)):
            raise TFError("보존 기간이 지나 정리된 첨부예요")
        return os.path.join(self.attach_dir, h)

    # ------------------------------------------------------------------ 엔진이 보내는 티켓
    def engine_send(self, sender, to, kind, title, body, data, fyi=False):
        """fyi=True — 사람 손이나 판단이 필요 없는 알림은 받는 쪽을 따로 깨우지 않는다(issue #258)."""
        return self.send(sender, to, kind, body, title=title, data=data, _trusted=True, fyi=fyi)

    def incident(self, module, reason, run=None, ticket=None, kind=None):
        """kind: 엔진이 나중에 다시 찾을 incident의 종류(예: charter_drift — R&R 반영 때 엔진이 닫는다)."""
        self.event("incident", module=module, run=run, reason=reason)
        if self._mod(self.cfg["leader"]):
            data = {"module": module, "reason": reason, "run": run, "ticket": ticket}
            if kind:
                data["kind"] = kind
            first = " ".join(reason.split())
            title = f"/{module} 이상: {first}"
            title = title if len(title) <= TITLE_MAX else title[:TITLE_MAX - 1] + "…"
            body = f"엔진이 /{module}에서 이상을 발견했어요.\n\n{reason}" + "".join(
                f"\n- **{k}**: {v}" for k, v in (("실행", run), ("티켓", ticket)) if v)
            self.engine_send("@engine", self.cfg["leader"], "incident", title, body, data)

    # ------------------------------------------------------------------ ⑦ 하트비트의 시간 사건
    def _waits_quota(self, mid, t, now):
        """사용량 한도로 쉬는 모듈의 todo 티켓이고 안 풀린 블로커가 없으면 True — 쉼이 끝나면 엔진이 스스로 다시 꺼내므로
        정기 일정의 건너뜀으로 세지 않는다(issue #547)."""
        b = self.store.meta_get(f"backoff:{mid}")
        return bool(b and not b.get("ended") and b["until"] > now and b.get("failure") == "quota" and t["status"] == "todo"
                    and not self.store.db.execute("SELECT 1 FROM blockers WHERE ticket_id=? AND resolved_at IS NULL",
                                                  (t["id"],)).fetchone())

    def tick_time(self, elapsed):
        """1. timer · 2. 기한·에이징 — 시간이 지나서 생기는 일만(ENGINE 3절). 생존·디스패치는 실행기가.
        바뀐 것이 있을 때만 _changed — 늘 부르면 하트비트 루프가 쉬지 않고 돈다(issue #267). 타이머 티켓은 send가 부른다."""
        now = self.clock()
        changed = False
        with self.lock:
            with self.store.tx():
                self.store.meta_set("active_seconds", self.store.active_seconds() + elapsed)
            active = self.store.active_seconds()
            holding = self.instance_holding()  # 인스턴스 멈춤 중엔 타이머 티켓을 만들지도 쌓지도 않는다(issue #448)
            for tm in [] if holding else self.store.db.execute("SELECT * FROM timers WHERE next_at<=?", (now,)).fetchall():
                with self.store.tx() as db:
                    db.execute("UPDATE timers SET next_at=? WHERE module=? AND name=?",
                               (self._timer_next(dict(tm), now), tm["module"], tm["name"]))
                open_ = self.store.db.execute(  # 같은 @timer 티켓이 아직 열려 있으면 쌓지 않는다(issue #126)
                    "SELECT id, status FROM tickets WHERE from_addr='@timer' AND to_addr=? AND kind=? "
                    "AND status IN ('todo','doing','paused') LIMIT 1", ("/" + tm["module"], tm["name"])).fetchone()
                skip_key = f"timer_skips:{tm['module']}:{tm['name']}"
                if open_:
                    self.event("timer.skipped", module=tm["module"], name=tm["name"], ticket=open_["id"])
                    if self._waits_quota(tm["module"], open_, now):
                        continue
                    # 같은 열린 티켓 때문에 연속 2번 건너뛰면 Leader에 한 번 알린다 — 조용히 멈추지 않게(issue #532)
                    prev = self.store.meta_get(skip_key) or {}
                    n = prev.get("n", 0) + 1 if prev.get("ticket") == open_["id"] else 1
                    with self.store.tx():
                        self.store.meta_set(skip_key, {"ticket": open_["id"], "n": n})
                    if n == 2:
                        self.incident(tm["module"], f"정기 일정 `{tm['name']}`이 {open_['id']}가 열려 있어 연속 {n}번 "
                                      "건너뛰어졌어요(timer.skipped). 그 티켓이 끝나야 다음 일정이 돌아요 — 블로커가 "
                                      "걸려 있거나 멈춰 있는지 봐 주세요.", ticket=open_["id"])
                    continue
                if self.store.meta_get(skip_key):
                    with self.store.tx():
                        self.store.meta_set(skip_key, None)
                self.engine_send("@timer", "/" + tm["module"], tm["name"], f"정기 일정 {tm['name']}",
                                 f"정기 일정 `{tm['name']}`이 돌아왔어요({_now_iso(now)}).",
                                 {"scheduled_at": _now_iso(now)})
                self.event("timer.fired", module=tm["module"], name=tm["name"])
            with self.store.tx() as db:
                for t in db.execute("SELECT * FROM tickets WHERE deadline IS NOT NULL AND deadline<=? AND deadline_noted=0 "
                                    "AND status NOT IN ('done','dropped','cancelled')", (now,)).fetchall():
                    changed = True
                    db.execute("UPDATE tickets SET deadline_noted=1 WHERE id=?", (t["id"],))
                    self.store.add_log(t["id"], "deadline_passed", {"ticket": t["id"]})
                    self.system_note(t["id"], "기한이 지났어요")
                    for w in db.execute("SELECT ticket_id FROM blockers WHERE blocker_id=? AND resolved_at IS NULL",
                                        (t["id"],)).fetchall():
                        self.store.add_log(w["ticket_id"], "deadline_passed", {"ticket": t["id"]})
                        self.system_note(w["ticket_id"], f"블로커 {t['id']}의 기한이 지나 한 번 깨워요")
                        db.execute("UPDATE tickets SET wake_once=1 WHERE id=?", (w["ticket_id"],))
                    self.event("deadline.passed", ticket=t["id"])
                for t in db.execute("SELECT id, priority FROM tickets WHERE status='todo' AND priority IN ('P2','P3') "
                                    "AND ? - waiting_since_active >= ?", (active, self.cfg["aging"])).fetchall():
                    changed = True
                    newp = {"P3": "P2", "P2": "P1"}[t["priority"]]
                    db.execute("UPDATE tickets SET priority=?, waiting_since_active=? WHERE id=?", (newp, active, t["id"]))
                    self.event("ticket.changed", ticket=t["id"], by="@engine", fields={"aging": newp})
        if holding:
            self.resume_tick(now)  # 멈춤 중엔 아무것도 안 하고, 다시 켰으면 업그레이드 한 번
        else:
            self.upgrade_tick(now)
        self.housekeep(now)
        self.alarm_tick(now)
        self.vcs_tick(now)
        if changed:
            self._changed()

    # ------------------------------------------------------------------ 엔진 사건 경보 (issue #341)
    def _alarm_note(self, type_, fields):
        if type_ == "incident":
            key = ("incident", fields.get("module"), " ".join(str(fields.get("reason") or "").split()))
        elif type_ == "ticket.transition" and fields.get("to") == "dropped":
            key = ("dropped",)
        elif type_ == "run.ended":
            key = ("runs",)
        else:
            return
        self._alarm_seen.setdefault(key, deque()).append(
            (self.clock(), fields.get("ticket"), fields.get("exit_code") not in (None, 0)))

    def alarm_tick(self, now):
        """창 안의 사건이 기준을 넘으면 /LN(설치돼 있을 때만)에 signal — 넘는 동안은 한 번만, 벗어났다 다시 넘으면 새로."""
        hits, mins = {}, ALARM_WINDOW // 60
        for key, q in list(self._alarm_seen.items()):
            while q and q[0][0] < now - ALARM_WINDOW:
                q.popleft()
            n = len(q)
            if not n:
                self._alarm_seen.pop(key, None)
            elif key[0] == "incident" and n >= ALARM_INCIDENTS:
                hits[key] = (f"/{key[1]} 같은 incident 반복: {key[2]}", f"{mins}분 동안 같은 incident {n}회")
            elif key[0] == "dropped" and n >= ALARM_DROPPED:
                hits[key] = ("포기 처리(dropped) 급증", f"{mins}분 동안 dropped {n}건")
            elif key[0] == "runs" and n >= ALARM_RUNS and (f := sum(x[2] for x in q)) * 2 > n:
                hits[key] = ("실행 실패율 급증", f"{mins}분 동안 실행 {n}회 중 {f}회 실패({f * 100 // n}%)")
        for key, (subject, note) in hits.items():
            if key in self._alarm_on or not self._mod("/LN"):
                continue
            refs = [t for t in dict.fromkeys(t for _, t, _ in self._alarm_seen[key] if t) if self.store.ticket(t)][-10:]
            title = subject if len(subject) <= TITLE_MAX else subject[:TITLE_MAX - 1] + "…"
            body = f"엔진 사건이 기준을 넘었어요(issue #341).\n\n- {note}" + (
                f"\n- 관련 티켓: {', '.join(refs)}" if refs else "")
            self.send("@engine", "/LN", "signal", body, title=title, refs=refs, _trusted=True,
                      data={"type": "result", "subject": subject, "note": note})
            self.event("alarm.sent", key=list(key), note=note)
        self._alarm_on = set(hits)

    # ------------------------------------------------------------------ 설정 영역 자동 커밋 (issue #403)
    def vcs_commit(self, author, message):
        """설정 영역(층 config.toml·rules.md, 홈의 역할·규칙·프롬프트·매니페스트·skills·tools·scripts·schemas·knowledge)에
        바뀐 것이 있으면 인스턴스 레포에 커밋한다. 레포가 아니면 한 번 알리고 끈다. 실패해도 엔진은 멈추지 않는다 —
        vcs.commit_failed만 남기고 다음 기회에 다시 담는다. 커밋했으면 {"commit","files"}, 아니면 None."""
        with self._vcs_lock:
            if not vcs.is_repo(self.project):
                if "repo" not in self._vcs_warned:
                    self._vcs_warned.add("repo")
                    self.event("vcs.off", reason="프로젝트 폴더가 git 최상위가 아니거나 rebase·merge 중이라 설정 영역을 커밋하지 않아요")
                return None
            self._vcs_warned.discard("repo")
            with self.lock:
                roots = [r["root"] for r in self.store.db.execute("SELECT root FROM modules")]
            try:
                files, skipped = vcs.area(self.project, roots)
                for home in sorted(set(skipped) - self._vcs_warned):
                    self._vcs_warned.add(home)
                    self.event("vcs.home_skipped", home=home, reason="홈에 자기 .git이 있어 인스턴스 레포에 담지 못해요. "
                               + self._home_git_help(os.path.join(self.project, home)))
                out = vcs.commit(self.project, files, author, message)
            except (vcs.VCSError, OSError, subprocess.SubprocessError) as ex:
                self.event("vcs.commit_failed", by=author, reason=str(ex)[:200])
                return None
            if out:
                self.event("vcs.committed", by=author, **out)
            return out

    def vcs_snapshot(self, author, message):
        """지금 설정 영역을 담은 커밋 ID — 바뀐 것이 없으면 HEAD. 레포가 아니거나 실패하면 None."""
        out = self.vcs_commit(author, message)
        if out:
            return out["commit"]
        try:
            return vcs.head(self.project) if vcs.is_repo(self.project) else None
        except (vcs.VCSError, OSError, subprocess.SubprocessError):
            return None

    def vcs_run_ended(self, rid, mid):
        """모듈 실행이 끝나면 그 모듈 이름과 실행·티켓 번호로 커밋한다. 같은 때 도는 다른 실행·사람의 변경이 섞일 수 있다."""
        tickets = self._run_tickets.pop(rid, [])
        return self.vcs_commit(mid, f"{mid}: 실행 {rid}" + (f" — {', '.join(tickets)}" if tickets else ""))

    def vcs_tick(self, now):
        """VCS_EVERY마다 실행과 무관한 변경(사람 손)을 @outer로 담는다. 모듈 실행(oneshot)이 돌고 있으면 그 실행 끝에 담기므로 미룬다."""
        if now - self._vcs_at < VCS_EVERY:
            return None
        with self.lock:
            busy = self.store.db.execute("SELECT 1 FROM runs WHERE status='running' AND mode='oneshot' LIMIT 1").fetchone()
        if busy:
            return None
        self._vcs_at = now
        return self.vcs_commit("@outer", "@outer: 실행과 무관한 설정 변경")

    # ------------------------------------------------------------------ 보존·백업 (OPERATIONS D12)
    def housekeep(self, now=None, force=False):
        """하루 한 번 보존 정리, backup_every마다 tickets.db 사본. 하트비트가 부르고, 마지막 시각은 meta에 남는다."""
        now = self.clock() if now is None else now
        out = {}
        if force or now - self.store.meta_get("housekeep_at", 0) >= 86400:
            out["events_pruned"] = self._prune_events(now - self.cfg["events_keep"])
            out["attachments_pruned"] = self._prune_attachments(now - self.cfg["attach_keep"])
            out["sessions_pruned"] = self._prune_sessions(now)
            with self.store.tx():
                self.store.meta_set("housekeep_at", now)
            self.event("engine.housekept", **out)
        if force or now - self.store.meta_get("backup_at", 0) >= self.cfg["backup_every"]:
            out["backup"] = self._backup(now)
        return out

    def _prune_sessions(self, now):
        """닫힌(또는 오래된) 티켓의 claude 세션 기록·파일을 지운다(issue #259) — 보통은 SDK가 실행 끝에 지운다."""
        homes = [r["root"] for r in self.store.db.execute("SELECT root FROM modules")]
        closed = ("done", "dropped", "cancelled")
        is_open = lambda tid: bool((t := self.store.ticket(tid)) and t["status"] not in closed)  # noqa: E731
        return sessions.prune(homes, is_open, now)

    def _prune_events(self, cutoff):
        if not os.path.exists(self.events_path):
            return 0
        with self._ev_lock:
            lk = self._open_events()  # 다른 프로세스의 덧붙이기와도 겹치지 않게 같은 파일 잠금
            try:
                keep, dropped = [], 0
                with open(self.events_path, encoding="utf-8") as f:
                    lines = f.readlines()
                for i, line in enumerate(lines):
                    try:
                        at = datetime.datetime.strptime(json.loads(line)["at"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
                    except (ValueError, KeyError, TypeError):
                        at = None  # 읽지 못한 줄은 판단하지 않고 남긴다
                    # 마지막 줄은 늘 남긴다 — 다음 사건의 순번(seq)을 이 줄에서 잇는다(issue #45)
                    if at is not None and at < cutoff and i < len(lines) - 1:
                        dropped += 1
                    else:
                        keep.append(line)
                if dropped:
                    with open(self.events_path + ".tmp", "w", encoding="utf-8") as f:
                        f.writelines(keep)
                    os.replace(self.events_path + ".tmp", self.events_path)
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)
                lk.close()
        return dropped

    def _prune_attachments(self, cutoff):
        """첨부는 그것을 참조하는 티켓이 모두 닫히고 cutoff보다 오래됐을 때만 지운다.
        참조 = 실린 티켓(ticket_attachments)·스레드 글(thread_attachments) 또는 결과가 복사된 로그. 아무 티켓에도 안 실린 첨부는 올린 시각으로 판단."""
        n = 0
        closed = ("done", "dropped", "cancelled")
        for a in self.store.db.execute("SELECT hash, created_at FROM attachments").fetchall():
            h = a["hash"]
            refs = self.store.db.execute(
                "SELECT DISTINCT t.status, t.updated_at FROM tickets t WHERE t.id IN ("
                "SELECT ticket_id FROM ticket_attachments WHERE hash IN (?1,?2) "
                "UNION SELECT ticket_id FROM thread_attachments WHERE hash IN (?1,?2) "
                "UNION SELECT ticket_id FROM log WHERE data LIKE ?3)", (h, "sha256:" + h, f"%{h}%")).fetchall()
            if refs:
                if any(r["status"] not in closed or r["updated_at"] >= cutoff for r in refs):
                    continue
            elif a["created_at"] >= cutoff:
                continue
            p = os.path.join(self.attach_dir, h)
            with self.lock, self.store.tx() as db:
                db.execute("DELETE FROM attachments WHERE hash=?", (h,))
                if os.path.exists(p):
                    os.remove(p)
            n += 1
        return n

    def _backup(self, now):
        os.makedirs(self.backup_dir, exist_ok=True)
        name = "tickets-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + ".db"
        tmp = os.path.join(self.backup_dir, name + ".tmp")
        self.store.backup(tmp)
        os.replace(tmp, os.path.join(self.backup_dir, name))
        olds = sorted(f for f in os.listdir(self.backup_dir) if f.startswith("tickets-") and f.endswith(".db"))
        for f in olds[:-self.cfg["backup_keep"]] if self.cfg["backup_keep"] > 0 else []:
            os.remove(os.path.join(self.backup_dir, f))
        with self.store.tx():
            self.store.meta_set("backup_at", now)
        self.event("engine.backup", file=name)
        return name

    def _changed(self):
        if self.on_change:
            self.on_change()
