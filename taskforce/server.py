"""② 티켓 API — 로컬 HTTP(유닉스 소켓). 모든 호출은 토큰으로 신원을 확인한 뒤 엔진 검사기를 거친다(ENGINE 4절)."""
import base64
import http.server
import json
import os
import signal
import socketserver
import threading
import time

from . import nodes
from .core import TFError
from .runner import Runner

# 모듈이 부를 수 있는 연산 → (엔진 메서드, 허용 인자)
OPS = {
    "send": ("send", {"to", "kind", "title", "body", "data", "priority", "blocks", "refs", "deadline", "attachments",
                     "dedupe", "fyi", "close_on_done", "after"}),
    "take": ("take", {"id"}),
    "done": ("done", {"id", "result", "attachments"}),
    "drop": ("drop", {"id", "reason"}),
    "progress": ("progress", {"id", "text"}),
    "note": ("note", {"id", "text", "attachments"}),
    "block": ("block", {"id", "blocker", "close_on_done"}),
    "unblock": ("unblock", {"id", "blocker"}),
    "await": ("await_", {"id", "command", "group", "timeout", "then", "cwd"}),  # issue #330
    "edit": ("edit", {"id", "title", "body", "data", "priority", "deadline", "refs", "attachments"}),  # issue #384
    "pause_ticket": ("pause_ticket", {"id", "reason"}),
    "resume_ticket": ("resume_ticket", {"id", "reason"}),
    "cancel": ("cancel", {"id", "reason"}),
    "supersede": ("supersede", {"id", "kind", "title", "body", "data", "to", "priority"}),
    "get": ("get", {"id"}),
    "similar": ("similar", {"id"}),
    "inbox": ("queue", set()),
    "backlog": ("queue", set()),
    "next": ("next", set()),
    "claim": ("claim", set()),
    "claim_fyi": ("claim_fyi", set()),
}


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class Service:
    """엔진 + 실행기 + API 서버 + 하트비트 — 한 층 = 프로세스 하나(ENGINE 1절)."""

    def __init__(self, engine):
        self.e = engine
        self.sock = os.path.join(engine.dir, "api.sock")
        if len(self.sock) > 100:  # 유닉스 소켓 경로 길이 제한(macOS 104바이트)
            import hashlib
            self.sock = "/tmp/tf-" + hashlib.sha256(engine.dir.encode()).hexdigest()[:12] + ".sock"
        self.runner = Runner(engine, "unix:" + self.sock)
        self._wake = threading.Event()
        self._work = threading.Condition()
        engine.on_change = self._changed

    def _changed(self):
        self._wake.set()
        with self._work:
            self._work.notify_all()

    def call(self, token, op, args):
        actor, run = self.runner.resolve(token)
        with self.e.lock, self.e.store.tx() as db:  # 어떤 호출이든 생존 신호로 친다
            db.execute("UPDATE runs SET last_alive_at=? WHERE id=?", (self.e.clock(), run))
        if op == "alive":
            return {"ok": True}
        if op == "wait":  # daemon용 — 꺼낼 티켓이 생길 때까지(최대 timeout초) 기다린다
            end = time.monotonic() + min(float(args.get("timeout", 20)), 30)
            while True:
                t = self.e.next(actor)
                left = end - time.monotonic()
                if t or left <= 0:
                    return t
                with self._work:
                    self._work.wait(timeout=min(left, 1.0))
        if op == "directory":
            return self.e.directory()
        if op == "timers":
            return self.e.timers(args.get("module"))
        if op == "rules":
            return self.e.rules_for(actor, args.get("module"))  # 부른 모듈 기준으로 쌓은 규칙(issue #54)
        if op == "charter":
            if args.get("pack"):
                return self.e.charter(args.get("module"), pack=args["pack"])
            return self.e.charter(args.get("module") or actor.lstrip("/"))
        if op == "update_charter":
            return self.e.update_charter(actor, args["module"], args.get("approval"))
        if op == "flow":  # 흐름 지표(issue #179) — Leader·AU·AR만
            return self.e.flow_stats(actor, args.get("since"), args.get("until"))
        if op == "usage":  # 티켓별 사용량(issue #255) — Leader·AU·AR만
            return self.e.usage_report(actor, args.get("since"), args.get("until"), args.get("limit", 200))
        if op == "observe":
            return self.e.observe(actor, args.get("since"), args.get("limit", 200), args.get("type"))
        if op == "subscribe":  # 실시간 구독(issue #45) — 순번 since_seq 다음 사건을 롱 폴링으로
            return self.e.subscribe(actor, args.get("since_seq"), args.get("on"), args.get("timeout", 20),
                                    args.get("limit", 500))
        if op == "logs":  # 실행 로그 전문(issue #46) — 그 실행의 모듈·Leader·AU만
            return self.e.run_logs(actor, args["run"])
        if op == "update_contract":
            return self.e.update_contract(actor, args["module"], args.get("approval"))
        if op == "install":
            return self.e.install_approved(actor, args["pack"], args.get("approval"))
        if op == "upgrade":
            return self.e.upgrade_approved(actor, args["pack"], args.get("approval"))
        if op == "uninstall":
            return self.e.uninstall(actor, args["module"], args.get("approval"))
        if op in ("pause", "resume"):
            return getattr(self.e, op)(actor, args["module"], args.get("reason", ""))
        if op == "restart":
            return self.e.request_restart(actor, args.get("reason", ""))
        if op == "engine_upgrade":  # tf 자가 업그레이드(issue #120) — check면 비교만
            return self.e.upgrade_check(actor) if args.get("check") else self.e.upgrade(actor, args.get("reason", ""))
        if op == "attach_put":
            return self.e.attach_put(actor, base64.b64decode(args["data"]), args.get("name"), args.get("mime"))
        if op == "share":
            return self.e.share(actor, args["ref"], args.get("name"))
        if op == "attach_get":
            return base64.b64encode(self.e.attach_get(actor, args["ref"])).decode()
        if op not in OPS:
            raise TFError(f"모르는 연산이에요: {op}")
        meth, allowed = OPS[op]
        extra = set(args) - allowed
        if extra:
            raise TFError(f"{op}에 없는 인자: {sorted(extra)}")
        a = dict(args)
        if op in ("inbox", "backlog"):
            return self.e.queue(actor, op)
        if op == "next":
            return self.e.next(actor)
        if op == "take":
            return self.e.take(actor, a["id"], run_id=run)
        if op == "claim":  # next + take를 한 번에(issue #52) — 동시 실행끼리 같은 티켓을 잡지 않게
            return self.e.claim(actor, run_id=run)
        if op == "claim_fyi":  # 쌓인 알림을 이번 실행으로 함께(issue #258)
            return self.e.claim_fyi(actor, run_id=run)
        if op == "send":
            return self.e.send(actor, run=run, **a)
        if "id" in a:
            a["tid"] = a.pop("id")
        return getattr(self.e, meth)(actor, **a)

    def _handler(self):
        svc = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def address_string(self):
                return "unix"

            def do_POST(self):
                op = self.path.rsplit("/", 1)[-1]
                token = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    args = json.loads(self.rfile.read(n) or b"{}")
                    res = {"ok": True, "result": svc.call(token, op, args)}
                    code = 200
                except TFError as ex:
                    res, code = {"ok": False, "error": str(ex)}, 400
                except Exception as ex:  # noqa: BLE001 — 엔진 버그는 issue 감
                    res, code = {"ok": False, "error": f"엔진 오류: {type(ex).__name__}: {ex}"}, 500
                body = json.dumps(res, ensure_ascii=False, default=str).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # 기다리던 모듈이 먼저 끝남(죽음 처리 등) — 받을 쪽이 없다

        return H

    def serve(self, beat=None, until=None):
        """하트비트 루프. until(callable)이 참이 되면 멈춘다(테스트용).
        SIGTERM·SIGINT(launchd·kill·Ctrl-C)를 받으면 루프를 멈추고 finally의 정리(모듈 종료)를 거친다(issue #24).
        재시작 요청(issue #33)이 있으면 oneshot 실행이 모두 끝난 뒤 같은 정리를 거쳐 그 요청을 돌려준다 —
        다시 띄우는 것(os.execv)은 부른 쪽(taskforce run)이 한다."""
        beat = beat or self.e.cfg["heartbeat"]
        stopping = []

        def _stop(signum, frame):
            stopping.append(signum)
            self._wake.set()

        old = {}
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT):
                old[sig] = signal.signal(sig, _stop)
        if os.path.exists(self.sock):
            os.unlink(self.sock)
        srv = _UnixHTTPServer(self.sock, self._handler())
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.runner.recover()
        prev = self.e.restart_request()
        if prev:  # 새로 떴으니 남아 있던 예약은 이미 이루어진 것
            self.e.clear_restart()
        self.e.event("engine.started", layer=self.e.cfg["layer"], hooks=len(self.e.hooks.specs) if self.e.hooks else 0,
                     **({"by": prev["by"], "reason": prev["reason"]} if prev else {}))
        synced = self.e.sync_pack_files()  # 코어 팩이 바꾼 파일을 팩 그대로인 홈에 반영(issue #317)
        self.e.upgrade_started(synced)  # 업그레이드 재시작이었으면 engine.upgraded(issue #122)
        self.e.revive_quota_drops()  # 사용량 한도를 실패로 세어 포기한 티켓을 한 번 되돌린다(issue #238)
        self.e.sync_pack_contracts()  # 코어 팩이 바꾼 받는 형식을 팩 그대로 쓰던 모듈에 반영(issue #221)
        self.e.check_schemas()  # 받는 형식 안 적힌 모듈이 있으면 Leader에 incident(issue #206)
        node_every = max(beat, self.e.cfg["heartbeat"])
        self._node(nodes.register, node_every)  # 노드 목록에 스스로 올린다 — 루트도 안쪽 층도(issue #78)
        last = node_at = time.monotonic()
        restart = None
        try:
            while not stopping and not (until and until()):
                now = time.monotonic()
                if now - node_at >= node_every:
                    self._node(nodes.touch)
                    node_at = now
                self.e.tick_time(now - last)    # 1·2. timer · 기한·에이징
                last = now
                self.runner.poll()              # 3. 생존 확인(oneshot은 프로세스 종료)
                req = self.e.restart_request()
                if req and not self.runner.oneshot_running():
                    restart = req               # 재시작 예약 + 기다릴 실행 없음 → 정리 후 다시 뜬다(issue #33)
                    break
                self.runner.dispatch()          # 4. 디스패치(재시작 예약 중에는 시작하지 않음 — 자동 업그레이드는 한동안 띄움)
                self._wake.wait(timeout=min(beat, 0.2) if self.runner.procs else beat)
                self._wake.clear()
        finally:
            srv.shutdown()
            srv.server_close()
            self.runner.shutdown()
            if os.path.exists(self.sock):
                os.unlink(self.sock)
            if restart:
                self.e.clear_restart()
                self.e.event("engine.restarting", by=restart["by"], reason=restart["reason"])
            else:
                self.e.event("engine.stopped", **({"signal": stopping[0]} if stopping else {}))
            for sig, h in old.items():
                signal.signal(sig, h)
            self._node(nodes.stopped)
        return restart

    def _node(self, fn, *args):
        """노드 목록 쓰기 — 실패해도 엔진은 계속 돈다(보기용 목록일 뿐)."""
        try:
            fn(self.e, *args)
        except (OSError, ValueError) as ex:
            self.e.event("node.write_failed", reason=f"{type(ex).__name__}: {ex}"[:200])
