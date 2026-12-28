"""⑥ 실행기 — 꺼낼 티켓이 있는 모듈을 깨운다(ENGINE 6절). 지금은 oneshot만 — daemon은 다음 단계."""
import hashlib
import json
import os
import secrets
import signal
import subprocess
import sys
import time
import tomllib

from . import nodes
from .core import AWAIT_ADDR, ERROR_MAX, TFError, _now_iso
from .sdk import claude as claude_sdk

TEMPFAIL = 75  # EX_TEMPFAIL — 일시적인 환경 실패(사용량 한도·인증·네트워크). 실패로 세지 않고 쉬었다 다시(issue #48)
BACKOFF_BASE = 60  # 첫 쉼(초) — 75로 끝날 때마다 두 배, 층 설정 tempfail_backoff_max까지
STOP_GRACE = 5.0  # 끊을 때 SIGTERM 뒤 기다리는 초 — SDK가 claude 그룹을 정리하는 시간(_kill_group 3초)보다 길게
WORK_KEEP_DAYS = 7  # 홈 work/ 바로 아래 임시 파일을 남기는 날 수(issue #498) — 설정 없이 고정


def prune_work(home, now=None):
    """홈 work/ 바로 아래에서 WORK_KEEP_DAYS일 넘게 바뀌지 않은 파일을 지운다(issue #498).
    하위 폴더(작업본·복제본)와 그 안은 건드리지 않는다. 지운 이름 목록을 돌려준다."""
    d = os.path.join(home, "work")
    cutoff = (time.time() if now is None else now) - WORK_KEEP_DAYS * 86400
    gone = []
    try:
        entries = list(os.scandir(d))
    except OSError:
        return gone
    for ent in entries:
        try:
            if ent.is_file(follow_symlinks=False) and ent.stat(follow_symlinks=False).st_mtime < cutoff:
                os.remove(ent.path)
                gone.append(ent.name)
        except OSError:
            pass
    return sorted(gone)


def _stop_group(proc, grace=STOP_GRACE):
    """모듈 그룹에 SIGTERM → grace초 뒤 SIGKILL. 바로 SIGKILL 하면 모듈이 따로 세션으로 띄운 claude가
    정리되지 않고 살아남아, 같은 티켓을 다시 받은 새 실행과 함께 일한다(issue #337)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # 리더가 끝났어도 그룹에 남은 손자까지
    except (ProcessLookupError, PermissionError):
        pass
    return proc.wait()


class Runner:
    def __init__(self, engine, api_address):
        self.e = engine
        self.api = api_address
        self.procs = {}  # run_id -> dict(proc, module, started, timeout, out)
        self.fail_streak = {}  # 모듈별 연속 실패(티켓을 잡기 전에 죽는 경우를 잡으려고)
        os.makedirs(os.path.join(self.e.dir, "runs"), exist_ok=True)

    # --- 토큰 → 신원 ---
    def resolve(self, token):
        h = hashlib.sha256(token.encode()).hexdigest()
        r = self.e.store.db.execute("SELECT id, module FROM runs WHERE token_hash=? AND status='running'", (h,)).fetchone()
        if not r:
            raise TFError("토큰이 올바르지 않거나 끝난 실행이에요")
        return "/" + r["module"], r["id"]

    def _secrets(self, names):
        p = os.path.join(self.e.dir, "secrets.toml")
        if not names or not os.path.exists(p):
            return {}
        with open(p, "rb") as f:
            allv = tomllib.load(f)
        return {n: str(allv[n]) for n in names if n in allv}

    # --- 깨우기 ---
    def start(self, mid, gate=None):
        """gate = 쉬는 모듈에서 사전 확인만 돌릴 티켓(issue #464) — 다른 티켓을 꺼내지 않게 엔진이 먼저 쥐여 준다."""
        man = self.e.refresh(mid)  # 홈에서 다시 읽음 — 내부는 반영, 계약은 등록값
        token = secrets.token_hex(32)
        with self.e.lock:
            if gate and gate not in [q[2] for q in self.gate_queue(mid)]:
                return None  # 그 사이 도는 실행이 꺼냈거나 상태가 바뀜
            with self.e.store.tx() as db:
                rid = self.e.store.next_id("R")
                db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,last_alive_at,status) VALUES(?,?,?,?,?,?,?)",
                           (rid, mid, man["run"]["mode"], hashlib.sha256(token.encode()).hexdigest(),
                            self.e.clock(), self.e.clock(), "running"))
                if gate:
                    before = self.e.store.ticket(gate)["started_at"]
                    self.e.take("/" + mid, gate, run_id=rid, gate=True)
                    b = self.e.store.meta_get(f"backoff:{mid}")
                    self.e.store.meta_set(f"backoff:{mid}", dict(b, gated=b.get("gated", []) + [gate]))
                    gate = {"ticket": gate, "started_at": before}
        home = self.e.home(mid)
        pruned = prune_work(home)
        if pruned:
            self.e.event("run.work_pruned", run=rid, module=mid, count=len(pruned), days=WORK_KEEP_DAYS)
        cmd = list(man["run"]["command"])
        if cmd[0].startswith("./") or cmd[0].startswith("../"):
            cmd[0] = os.path.normpath(os.path.join(home, cmd[0]))
        env = {k: v for k, v in os.environ.items() if not k.startswith("TF_")}
        # 모듈의 "python3"·"tf"가 엔진과 같은 파이썬(venv 설치본)을 가리키게 엔진 파이썬의 bin을 PATH 맨 앞에(issue #29)
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
        env.update({"TF_ADDR": "/" + mid, "TF_TOKEN": token, "TF_API": self.api, "TF_HOME": home, "TF_RUN": rid, "TF_LAYER": self.e.cfg["layer"],
                    "TF_MODULE_ROOT": home,
                    "TF_NODE": nodes.node_id(self.e)})  # 안에서 뜨는 tf가 부모로 삼는다(issue #78)
        env.update(self._secrets(man["run"]["secrets"]))
        if gate:
            env["TF_GATE_ONLY"] = gate["ticket"]
        out_path = os.path.join(self.e.dir, "runs", rid + ".out")
        out = open(out_path, "wb")
        err = open(os.path.join(self.e.dir, "runs", rid + ".err"), "wb")
        try:
            proc = subprocess.Popen(cmd, cwd=home, env=env, stdout=out, stderr=err, start_new_session=True)
        except OSError as ex:
            out.close()
            err.close()
            self.e.event("run.start_failed", run=rid, module=mid, reason=f"{type(ex).__name__}: {ex}"[:300])
            self._end(rid, mid, 127, {"note": f"실행 실패: {ex}"}, gate=gate)
            return rid
        with self.e.lock, self.e.store.tx() as db:
            db.execute("UPDATE runs SET pid=? WHERE id=?", (proc.pid, rid))
        self.procs[rid] = {"proc": proc, "module": mid, "started": self.e.clock(), "timeout": man["run"]["timeout"],
                           "mode": man["run"]["mode"], "claude": not gate and self.uses_claude(mid, man["run"]),
                           "out": out, "err": err, "out_path": out_path, "gate": gate}
        self.e.event("run.started", run=rid, module=mid, **({"gate": gate["ticket"]} if gate else {}))
        return rid

    def running_modules(self):
        return {p["module"] for p in self.procs.values()}

    def running_count(self, mid):
        return sum(1 for p in self.procs.values() if p["module"] == mid)

    def _idle_runs(self, mid):
        """그 모듈의 실행 중 아직 티켓을 쥐지 않은 것 — 막 떠서 곧 next·take 할 실행."""
        rids = [rid for rid, p in self.procs.items() if p["module"] == mid]
        if not rids:
            return 0
        held = {r["run_id"] for r in self.e.store.db.execute(
            f"SELECT DISTINCT run_id FROM tickets WHERE status='doing' AND run_id IN ({','.join('?' * len(rids))})",
            rids)}
        return sum(1 for rid in rids if rid not in held)

    def oneshot_running(self):
        """끝나기를 기다려야 하는 실행 수 — daemon은 스스로 끝나지 않으니 재시작 때 종료 정리로 끈다.
        tf await 명령도 기다리지 않는다 — 긴 빌드가 재시작을 막지 않게 끄고, 다시 뜨면 lost → todo로 다시 돈다(issue #330).
        자동 업그레이드 재시작만 예약 뒤 30분까지 기다린다(issue #553)."""
        skip = ("daemon",) if self.e.restart_waits_await() else ("daemon", "await")
        return sum(1 for p in self.procs.values() if p.get("mode") not in skip)

    def _slots(self):
        """(실행 수, await 수) — await는 실행 자리를 쓰지 않고 같은 상한으로 따로 센다(issue #462)."""
        awaits = sum(1 for p in self.procs.values() if p.get("await"))
        return len(self.procs) - awaits, awaits

    # --- 생존 확인 · 종료 처리 ---
    def poll(self):
        for rid, p in list(self.procs.items()):
            code = p["proc"].poll()
            if code is None and p.get("mode") == "daemon":  # 생존 신호가 3번 끊기면 죽은 것으로
                r = self.e.store.db.execute("SELECT last_alive_at FROM runs WHERE id=?", (rid,)).fetchone()
                if self.e.clock() - (r["last_alive_at"] or p["started"]) > \
                        self.e.cfg["alive_interval"] * self.e.cfg["alive_misses"]:
                    _stop_group(p["proc"])
                    code = -9
                    p["reason"] = "생존 신호가 끊겨 끊었어요"
                    self.e.event("run.lost", run=rid, module=p["module"], reason="생존 신호 끊김")
            if code is None and p.get("await") and (why := self._await_cancelled(p["await"])):
                code = _stop_group(p["proc"])
                p["cancelled"] = True
                p["reason"] = why
            elif code is None and p["timeout"] and self.e.clock() - p["started"] > p["timeout"]:
                code = _stop_group(p["proc"])
                p["reason"] = "실행 시간 제한을 넘겨 끊었어요"
                self.e.event("run.timeout", run=rid, module=p["module"], timeout=p["timeout"], reason=p["reason"])
            if code is None:
                continue
            if p.get("await"):
                del self.procs[rid]
                self._end_await(rid, p, code)
                continue
            p["out"].close()
            p["err"].close()
            summary = None
            try:
                with open(p["out_path"], "rb") as f:
                    lines = [x for x in f.read().decode("utf-8", "replace").splitlines() if x.strip()]
                if lines:
                    summary = json.loads(lines[-1])
            except (OSError, ValueError):
                summary = None
            del self.procs[rid]
            self._end(rid, p["module"], code, summary, p.get("reason"), gate=p.get("gate"))
            self.e.vcs_run_ended(rid, p["module"])  # 실행이 바꾼 설정 영역을 인스턴스 레포에(issue #403)

    def _failure(self, rid, summary, reason=None):
        """(실패 종류, 에러 메시지) — 종류는 모듈(SDK)이 실행 요약에 실은 failure를 그대로 옮긴다(엔진은 판단하지 않음).
        메시지는 요약의 error, 없으면 실행 stderr의 끝부분. 엔진이 끊은 경우(시간 제한·생존 신호)는 그 이유를 앞에 붙인다."""
        s = summary if isinstance(summary, dict) else {}
        kind = s.get("failure") if isinstance(s.get("failure"), str) and s.get("failure") else None
        msg = s.get("error") if isinstance(s.get("error"), str) else ""
        if not msg.strip():
            try:
                with open(os.path.join(self.e.dir, "runs", rid + ".err"), "rb") as f:
                    f.seek(0, os.SEEK_END)
                    f.seek(max(0, f.tell() - 8192))
                    msg = f.read().decode("utf-8", "replace")
            except OSError:
                msg = ""
        msg = msg.strip()
        if reason:
            msg = reason + ("\n" + msg if msg else "")
        if len(msg) > ERROR_MAX:
            msg = "…" + msg[-(ERROR_MAX - 1):]
        return (kind[:40] if kind else None), msg

    def _backoff(self, mid, summary, failure=None):
        """75로 끝난 모듈을 쉬게 한다 — 1분 → 2분 → 4분 … 최대 tempfail_backoff_max. 요약에 retry_after(초)가 있으면 그 값.
        정상(0)으로 한 번 끝나면 처음부터 센다. 엔진 재시작에도 이어지게 meta에 둔다."""
        e = self.e
        prev = e.store.meta_get(f"backoff:{mid}") or {}
        n = int(prev.get("attempt", 0)) + 1
        ra = summary.get("retry_after") if isinstance(summary, dict) else None
        if isinstance(ra, (int, float)) and not isinstance(ra, bool) and ra > 0:
            secs = float(ra)
        else:
            secs = min(BACKOFF_BASE * 2 ** min(n - 1, 30), e.cfg["tempfail_backoff_max"])
        info = {"attempt": n, "seconds": secs, "until": e.clock() + secs, "ended": False, "failure": failure}
        if prev.get("gated") and not prev.get("ended") and e.clock() < prev["until"]:
            info["gated"] = prev["gated"]  # 쉬는 중에 끝난 다른 실행이 쉼을 늘림 — 같은 쉼이니 게이트를 다시 돌리지 않는다(issue #464)
        e.store.meta_set(f"backoff:{mid}", info)
        return info

    def _end(self, rid, mid, code, summary, reason=None, gate=None):
        e = self.e
        failure, msg = self._failure(rid, summary, reason) if code != 0 else (None, "")
        if gate:
            return self._end_gate(rid, mid, code, summary, failure, msg, gate)
        if code == TEMPFAIL:
            return self._end_tempfail(rid, mid, code, summary, failure, msg)
        with e.lock:
            held = [r["id"] for r in e.store.db.execute(
                "SELECT id FROM tickets WHERE run_id=? AND status='doing'", (rid,))]
            with e.store.tx() as db:
                db.execute("UPDATE runs SET ended_at=?, exit_code=?, status=?, summary=? WHERE id=?",
                           (e.clock(), code, "ok" if code == 0 else "failed",
                            json.dumps(summary, ensure_ascii=False) if summary is not None else None, rid))
                for tid in held:
                    if code == 0:  # 정상 종료 — 아직 doing이면 그냥 내려놓는다
                        db.execute("UPDATE tickets SET status='todo', run_id=NULL, updated_at=? WHERE id=?", (e.clock(), tid))
                        e.event("ticket.transition", ticket=tid, **{"from": "doing", "to": "todo"}, by="@engine",
                                reason="run ended")
                        e.system_note(tid, f"실행 {rid}이 끝났는데 아직 doing이라 내려놓음(doing → todo) — 다시 깨워요")
                    else:
                        t = e.store.ticket(tid)
                        n = t["fail_count"] + 1
                        e.store.add_log(tid, "run_failed", {"run": rid, "exit_code": code, "failure": failure})
                        e.error_note(tid, f"실행 {rid} 실패 — 종료 코드 {code} · 종류 {failure or '알 수 없음'}"
                                          + (f"\n{msg}" if msg else "") + f"\n(전문: taskforce logs · API logs {rid})")
                        if n >= 2:
                            db.execute("UPDATE tickets SET fail_count=? WHERE id=?", (n, tid))
                            e.system_note(tid, f"실패 {n}회째 — 포기 처리해요")
                            e._close(db, dict(t, fail_count=n), "dropped", f"실행 {n}회 실패(마지막 {rid}, 코드 {code})",
                                     "@engine")
                        else:
                            db.execute("UPDATE tickets SET status='todo', run_id=NULL, fail_count=?, updated_at=? WHERE id=?",
                                       (n, e.clock(), tid))
                            e.event("ticket.transition", ticket=tid, **{"from": "doing", "to": "todo"}, by="@engine",
                                    reason="run failed")
                            e.system_note(tid, f"실패 {n}회째 — 다시 todo로(2회 실패하면 포기 처리)")
            e.event("run.ended", run=rid, module=mid, exit_code=code, summary=summary,
                    **({"failure": failure, "error": msg[:200]} if code != 0 else {}))
            self._denied(rid, mid, summary)
            if e.store.module(mid):
                e.refresh(mid)  # 실행 중 모듈이 홈에서 바꾼 내부(run·timers)를 바로 반영 — 다음 깨울 때까지 미루지 않는다
            # 티켓을 잡기도 전에 죽는 모듈은 티켓 규칙으로 안 잡힌다 — 연속 2회 실패면 멈추고 Leader에 알린다(D12)
            self.fail_streak[mid] = 0 if code == 0 else self.fail_streak.get(mid, 0) + 1
            if code == 0 and e.store.meta_get(f"backoff:{mid}"):
                e.store.meta_set(f"backoff:{mid}", None)  # 정상으로 끝남 — 쉼 길이를 처음부터(issue #48)
            if code != 0 and not held and self.fail_streak[mid] >= 2:
                e.set_paused(mid, "@engine", f"연속 {self.fail_streak[mid]}회 실패")
                self.fail_streak[mid] = 0  # 다시 켜면 처음부터 센다
                e.incident(mid, "연속 2회 실패해 실행을 멈췄어요(resume이나 재등록하면 다시 깨움)", run=rid)
            for tid in held:
                t = e.store.ticket(tid)
                if code != 0 and t["status"] == "dropped":
                    if t["from_addr"] == "@engine" and t["kind"] == "incident":
                        # incident 처리 실패로 또 incident를 보내면 끝없이 이어진다 — 사건만 남긴다(issue #81)
                        e.event("incident", module=mid, run=rid, reason=f"실행 2회 실패로 {tid}(incident)를 포기 처리")
                    else:
                        e.incident(mid, f"실행 2회 실패로 {tid}를 포기 처리", run=rid, ticket=tid)

    def _denied(self, rid, mid, summary):
        """무인 실행이 권한 확인에 막힌 호출(summary.usage.permission_denials)을 처리한 첫 티켓의 스레드(error)와
        run.permission_denied에 "사람이 해야 함"으로 남긴다(issue #413). 다른 길로 끝냈을 수도 있어 상태는 안 바꾼다."""
        usage = summary.get("usage") if isinstance(summary, dict) else None
        denials = [d for d in (usage.get("permission_denials") or [] if isinstance(usage, dict) else [])
                   if isinstance(d, dict)]
        handled = summary.get("handled") if denials else None
        tid = handled[0] if isinstance(handled, list) and handled and isinstance(handled[0], str) else None
        if not tid or not self.e.store.ticket(tid):
            return
        self.e.event("run.permission_denied", run=rid, module=mid, ticket=tid, denials=denials)
        self.e.error_note(tid, f"실행 {rid}이 권한 확인에 막혔어요 — 무인 실행이라 답할 사람이 없었어요\n"
                               + "".join(f"- 사람이 해야 함: {d.get('tool')} {d.get('target') or ''}".rstrip() + "\n"
                                         for d in denials)
                               + "티켓 상태는 바꾸지 않았어요(다른 길로 끝냈을 수도 있어요)")

    def _end_tempfail(self, rid, mid, code, summary, failure, msg):
        """종료 코드 75 — 환경 때문에 못 한 것. 잡고 있던 티켓은 실패로 세지 않고 todo로, 모듈은 잠시 쉰다(issue #48).
        엔진은 이유를 판단하지 않고 종료 코드만 본다(T-0069). 연속 실패 멈춤(fail_streak)에도 세지 않는다."""
        e = self.e
        with e.lock:
            held = [r["id"] for r in e.store.db.execute(
                "SELECT id FROM tickets WHERE run_id=? AND status='doing'", (rid,))]
            with e.store.tx() as db:
                db.execute("UPDATE runs SET ended_at=?, exit_code=?, status=?, summary=? WHERE id=?",
                           (e.clock(), code, "failed",
                            json.dumps(summary, ensure_ascii=False) if summary is not None else None, rid))
                b = self._backoff(mid, summary, failure)
                at = _now_iso(b["until"])
                for tid in held:
                    e.store.add_log(tid, "run_tempfail", {"run": rid, "exit_code": code, "failure": failure,
                                                          "retry_at": at})
                    e.error_note(tid, f"실행 {rid} 일시 실패 — 종료 코드 {code} · 종류 {failure or '알 수 없음'}"
                                      + (f"\n{msg}" if msg else "")
                                      + f"\n실패로 세지 않아요. {mid}는 {b['seconds']:g}초 쉬고 {at}에 다시 시도해요"
                                      + f"\n(전문: taskforce logs · API logs {rid})")
                    db.execute("UPDATE tickets SET status='todo', run_id=NULL, updated_at=? WHERE id=?", (e.clock(), tid))
                    e.event("ticket.transition", ticket=tid, **{"from": "doing", "to": "todo"}, by="@engine",
                            reason="run tempfail")
            e.event("run.ended", run=rid, module=mid, exit_code=code, summary=summary, failure=failure, error=msg[:200])
            self._denied(rid, mid, summary)
            e.event("module.backoff", module=mid, attempt=b["attempt"], seconds=b["seconds"], until=at,
                    failure=failure, run=rid)
            if e.store.module(mid):
                e.refresh(mid)

    def _end_gate(self, rid, mid, code, summary, failure, msg, gate):
        """쉬는 중 사전 확인만 돌린 실행의 끝(issue #464) — 아직 doing이면 할 일이 있는 것: todo로 돌려 쉼이 끝난 뒤 평소대로 처리한다.
        어떻게 끝났든 쉼을 끝내거나 늘리지 않고, 티켓 실패·연속 실패에 세지 않는다. 꺼내는 순서도 그대로(started_at을 되돌린다)."""
        e = self.e
        with e.lock:
            with e.store.tx() as db:
                db.execute("UPDATE runs SET ended_at=?, exit_code=?, status=?, summary=? WHERE id=?",
                           (e.clock(), code, "ok" if code == 0 else "failed",
                            json.dumps(summary, ensure_ascii=False) if summary is not None else None, rid))
                for r in db.execute("SELECT id, started_at FROM tickets WHERE run_id=? AND status='doing'", (rid,)).fetchall():
                    at = gate["started_at"] if r["id"] == gate["ticket"] else r["started_at"]
                    db.execute("UPDATE tickets SET status='todo', run_id=NULL, started_at=?, updated_at=? WHERE id=?",
                               (at, e.clock(), r["id"]))
                    e.event("ticket.transition", ticket=r["id"], **{"from": "doing", "to": "todo"}, by="@engine",
                            reason="gate only")
                    e.system_note(r["id"], f"쉬는 중 사전 확인(게이트)으로 닫히지 않아 내려놓음(실행 {rid}, 종료 코드 {code}) — "
                                           "실패로 세지 않고, 쉼이 끝나면 평소대로 처리해요")
            e.event("run.ended", run=rid, module=mid, exit_code=code, summary=summary,
                    **({"failure": failure, "error": msg[:200]} if code != 0 else {}))
            if e.store.module(mid):
                e.refresh(mid)

    def gate_queue(self, mid):
        """쉬는 모듈에서 사전 확인만 돌릴 티켓(issue #464) — work_queue 가운데 agent.toml [gates]가 있는 종류이고,
        claude가 하던 일을 잇는 것(블로커가 풀렸거나 note로 깨움)이 아니며, 이번 쉼에 아직 안 돌린 것."""
        m, b = self.e.store.module(mid), self.e.store.meta_get(f"backoff:{mid}")
        if not m or not b or "taskforce.sdk.agent_module" not in m["manifest"]["run"]["command"]:
            return []
        try:
            with open(os.path.join(self.e.home(mid), "agent.toml"), "rb") as f:
                gates = tomllib.load(f).get("gates") or {}
        except (OSError, tomllib.TOMLDecodeError):
            return []
        if not gates:
            return []
        out = []
        for q in self.e.work_queue(mid):
            t = self.e.store.ticket(q[2])
            if gates.get(t["kind"]) and not t["wake_once"] and q[2] not in b.get("gated", []) \
                    and not self.e.store.db.execute("SELECT 1 FROM log WHERE ticket_id=? AND type='blocker_resolved'",
                                                    (q[2],)).fetchone():
                out.append(q)
        return out

    def backing_off(self, mid):
        """쉬는 중이면 True. 쉼이 끝났으면 처음 한 번 module.backoff_ended를 남긴다(쉼 횟수는 정상 종료 때 초기화)."""
        b = self.e.store.meta_get(f"backoff:{mid}")
        if not b or b.get("ended"):
            return False
        if self.e.clock() < b["until"]:
            return True
        with self.e.lock, self.e.store.tx():
            self.e.store.meta_set(f"backoff:{mid}", dict(b, ended=True))
        self.e.event("module.backoff_ended", module=mid, attempt=b["attempt"])
        return False

    def recover(self):
        """엔진 재시작 — 이 프로세스가 모르는 running 실행은 lost, 잡은 티켓은 todo로(실패로 세지 않음)."""
        e = self.e
        with e.lock, e.store.tx() as db:
            for r in db.execute("SELECT id, module FROM runs WHERE status='running'").fetchall():
                if r["id"] in self.procs:
                    continue
                held = [t["id"] for t in db.execute(
                    "SELECT id FROM tickets WHERE run_id=? AND status='doing'", (r["id"],)).fetchall()]
                db.execute("UPDATE runs SET status='lost', ended_at=? WHERE id=?", (e.clock(), r["id"]))
                db.execute("UPDATE tickets SET status='todo', run_id=NULL WHERE run_id=? AND status='doing'", (r["id"],))
                e.event("run.lost", run=r["id"], module=r["module"], reason="엔진 재시작 때 남아 있던 실행")
                for tid in held:
                    e.event("ticket.transition", ticket=tid, **{"from": "doing", "to": "todo"}, by="@engine",
                            reason="engine restart")
                    e.system_note(tid, f"엔진이 다시 떠서 실행 {r['id']}을 잃음(doing → todo, 실패로 세지 않음)")
        for m in e.store.modules():  # 꺼져 있던 동안 홈에서 바뀐 내부도 켜질 때 반영
            e.refresh(m["id"])

    def dispatch(self):
        """4. 디스패치 — oneshot은 꺼낼 티켓이 있을 때, daemon은 늘 떠 있게.
        모듈마다 run.concurrency(기본 1, daemon은 1)까지, 층 전체 실행 안전 상한 max_concurrency 안에서(issue #52, await는 따로 셈 #462).
        oneshot은 아직 티켓을 쥐지 않은 실행 수보다 꺼낼 티켓이 많을 때만 하나 더 띄운다 — 일 없는 실행을 만들지 않는다."""
        if self.e.restart_holding():  # 재시작 예약 중에는 새 실행을 시작하지 않는다(issue #33, 자동 업그레이드는 #227)
            return
        if self.e.instance_holding():  # 인스턴스 멈춤·다시 켜며 업그레이드 중(issue #448)
            return
        cap = self.e.cfg["max_concurrency"]
        ready = {}  # 칸을 나눌 oneshot 모듈 → 꺼낼 티켓(next 순서)
        resting = set()  # 환경 실패(75)로 쉬는 모듈 — 티켓은 쌓이기만 하고(issue #48) 사전 확인만 돈다(issue #464)
        for m in self.e.store.modules():
            mid = m["id"]
            if self.e.store.meta_get(f"paused:{mid}", False):
                continue
            if self.backing_off(mid):
                resting.add(mid)
            if m["manifest"]["run"]["mode"] == "daemon":
                if mid not in resting and not self.running_count(mid) and self._slots()[0] < cap:
                    self.start(mid)
                continue
            ready[mid] = self.gate_queue(mid) if mid in resting else self.e.work_queue(mid)
        # 빈 칸마다 모든 모듈의 다음 티켓 중 우선순위 → 오래 기다린 순으로 고른다 — 모듈 이름 순이 아니다(issue #247)
        free = None  # 이 엔진이 더 띄워도 되는 claude 실행 수 — 처음 필요할 때 센다
        while self._slots()[0] < cap:
            best = None
            for mid, queue in ready.items():
                run = self.e.store.module(mid)["manifest"]["run"]  # start가 홈을 다시 읽음 — 바뀐 값으로
                idle = self._idle_runs(mid)
                if self.running_count(mid) >= max(1, int(run.get("concurrency", 1))) or len(queue) <= idle:
                    continue
                claude = mid not in resting and self.uses_claude(mid, run)
                if claude:
                    free = self.claude_free() if free is None else free
                    if free <= 0:
                        continue
                if best is None or queue[idle] < best[0]:
                    best = (queue[idle], mid, claude)
            if best is None:
                break
            q, mid, claude = best
            if mid in resting:
                ready[mid].remove(q)  # 엔진이 먼저 쥐여 주므로 idle로 세지 않는다
                rid = self.start(mid, gate=q[2])
            else:
                rid = self.start(mid)
            if rid not in self.procs:  # 띄우지 못함(start_failed) — 이번 박자에는 더 안 띄운다
                del ready[mid]
            elif claude:
                free -= 1
        self._dispatch_await(cap)

    # --- tf await(issue #330) — @await에게 온 티켓의 명령을 claude 없이 돌리는 내장 스크립트 워커 ---
    AWAIT_TAIL = 40  # 결과에 넣을 로그 끝 줄 수 — 더 길면 전문을 첨부로

    def _await_cancelled(self, tid):
        """취소된 await면 결과에 적을 이유, 아니면 None — await의 주인은 엔진이라 취소 요청을 엔진이 처리한다(issue #462)."""
        r = self.e.store.db.execute("SELECT data FROM log WHERE ticket_id=? AND type='cancel_request' ORDER BY seq DESC LIMIT 1",
                                    (tid,)).fetchone()
        if not r:
            return None
        d = json.loads(r["data"])
        return f"{d['by']}가 취소함" + (f": {d['reason']}" if d.get("reason") else "")

    def _dispatch_await(self, cap):
        """꺼낼 수 있는 await 티켓을 순서대로 — 그룹마다 [await.groups] 동시 실행 수(없는 그룹은 1)까지, 그룹 없는 것은
        await 전체 상한 cap(= max_concurrency, 실행과 따로 셈)까지. 취소 요청이 남은 것(엔진이 다시 뜬 뒤)은 시작하지 않고 닫는다."""
        e = self.e
        running = {}
        for p in self.procs.values():
            if p.get("await"):
                running[p["group"]] = running.get(p["group"], 0) + 1
        for r in e.store.db.execute("SELECT t.id, t.data FROM tickets t WHERE " + e.READY + e.READY_ORDER,
                                    e._ready_args(AWAIT_ADDR)).fetchall():
            if why := self._await_cancelled(r["id"]):
                with e.lock, e.store.tx() as db:
                    db.execute("DELETE FROM meta WHERE key=?", (f"await_start:{r['id']}",))
                    e._close(db, e.store.ticket(r["id"]), "cancelled", f"await 결과: {why} — 다시 시작하지 않음", "@engine")
                e._changed()
                continue
            if self._slots()[1] >= cap:
                continue
            g =json.loads(r["data"] or "{}").get("group")
            if g is not None and running.get(g, 0) >= e.cfg["await_groups"].get(g, 1):
                continue
            self._start_await(r["id"])
            running[g] = running.get(g, 0) + 1

    def _start_await(self, tid):
        e = self.e
        t = e.store.ticket(tid)
        d = json.loads(t["data"])
        command = list(d["command"])
        with e.lock, e.store.tx() as db:
            rid = e.store.next_id("R")
            db.execute("INSERT INTO runs(id,module,mode,token_hash,started_at,last_alive_at,status) VALUES(?,?,?,?,?,?,?)",
                       (rid, AWAIT_ADDR, "await", hashlib.sha256(secrets.token_bytes(32)).hexdigest(),
                        e.clock(), e.clock(), "running"))
            # 엔진이 다시 떠도 원래 기한을 지키게 처음 시작 시각·다시 시작한 횟수를 남긴다(issue #428)
            st = e.store.meta_get(f"await_start:{tid}")
            st = {"at": e.clock(), "restarts": 0} if st is None else dict(st, restarts=st["restarts"] + 1)
            e.store.meta_set(f"await_start:{tid}", st)
            elapsed = max(0, int(e.clock() - st["at"]))
            if st["restarts"]:
                if len(command) == 2 and command[0] == "sleep" and command[1].isdigit():  # 순수 시간 기다리기는 남은 만큼만
                    command[1] = str(max(0, int(command[1]) - elapsed))
                e.system_note(tid, f"엔진이 다시 떠서 명령을 다시 시작함({st['restarts']}번째) — 처음 시작 뒤 {elapsed}초 지남")
        e.take(AWAIT_ADDR, tid, run_id=rid)
        m = e.store.module(d["module"])
        # 환경은 그 모듈의 실행과 같게(비밀 값도 그 모듈 매니페스트대로) — 다만 토큰은 주지 않는다(명령은 티켓을 다루지 않는다)
        env = {k: v for k, v in os.environ.items() if not k.startswith("TF_")}
        env["PATH"] = os.path.dirname(sys.executable) + os.pathsep + env.get("PATH", "")
        env.update({"TF_HOME": e.home(d["module"]), "TF_LAYER": e.cfg["layer"], "TF_RUN": rid,
                    "TF_AWAIT": tid,  # 명령 안의 tf가 이 await를 바로 실패로 끝내게(issue #374)
                    # 다시 시작된 명령이 남은 만큼만 기다리게(issue #428)
                    "TF_AWAIT_STARTED_AT": str(int(st["at"])), "TF_AWAIT_ELAPSED": str(elapsed),
                    "TF_AWAIT_RESTARTS": str(st["restarts"])})
        env.update(self._secrets(m["manifest"]["run"]["secrets"] if m else []))
        out_path = os.path.join(e.dir, "runs", rid + ".out")
        # 스크립트가 tf의 오류 출력을 삼켜도 끝낸 이유가 log_tail에 남게 tf가 로그에 직접 덧붙인다(issue #510) — 그래서 덧붙이기 모드
        env["TF_AWAIT_LOG"] = out_path
        out = open(out_path, "ab")
        p = {"module": AWAIT_ADDR, "started": e.clock(), "timeout": d["timeout"], "mode": "await", "claude": False,
             "out": out, "out_path": out_path, "await": tid, "group": d.get("group"),
             "queued": e.clock() - t["created_at"], "then": d.get("then"), "command": command,
             "restarts": st["restarts"]}
        try:
            p["proc"] = subprocess.Popen(command, cwd=d["cwd"], env=env, stdout=out, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as ex:
            out.write(f"실행하지 못했어요: {type(ex).__name__}: {ex}\n".encode())
            return self._end_await(rid, p, 127)
        with e.lock, e.store.tx() as db:
            db.execute("UPDATE runs SET pid=? WHERE id=?", (p["proc"].pid, rid))
        self.procs[rid] = p
        e.event("run.started", run=rid, module=AWAIT_ADDR, ticket=tid)

    def _end_await(self, rid, p, code):
        """명령이 끝남 — 결과(exit·queued_s·run_s·log_tail, 긴 로그는 첨부)로 await 티켓을 닫으면 기다리던 티켓이 깨어난다.
        0이면 done, 취소돼 끊었으면 cancelled, 아니면 dropped. 판단은 하지 않는다 — 깨어난 모듈이 결과를 보고 정한다(T-0069)."""
        e = self.e
        p["out"].close()
        tid = p["await"]
        run_s = round(e.clock() - p["started"])
        with open(p["out_path"], "rb") as f:
            raw = f.read()
        lines = raw.decode("utf-8", "replace").rstrip().splitlines()
        tail = "\n".join(lines[-self.AWAIT_TAIL:])[-ERROR_MAX:]
        att = e.attach_put(AWAIT_ADDR, raw, name=f"{tid}.log", mime="text/plain") \
            if len(tail) < len("\n".join(lines)) else None
        how = p.get("reason") or ("성공" if code == 0 else "실패")
        result = ((f"깨어나면 할 일: {p['then']}\n" if p.get("then") else "")
                  + f"await 결과: {how} — 종료 코드 {code} (줄 대기 {round(p['queued'])}초 · 실행 {run_s}초)\n\n"
                  + f"- exit: {code}\n- queued_s: {round(p['queued'])}\n- run_s: {run_s}\n"
                  + (f"- restarts: {p['restarts']} (엔진 재시작으로 명령을 다시 시작한 횟수)\n" if p.get("restarts") else "")
                  + (f"- log: 전문은 첨부 {att}\n" if att else "")
                  + "- log_tail:\n\n```\n" + tail + "\n```")
        with e.lock, e.store.tx() as db:
            db.execute("DELETE FROM meta WHERE key=?", (f"await_start:{tid}",))
            db.execute("UPDATE runs SET ended_at=?, exit_code=?, status=? WHERE id=?",
                       (e.clock(), code, "ok" if code == 0 else "failed", rid))
            if att:
                db.execute("INSERT OR IGNORE INTO ticket_attachments(ticket_id,hash) VALUES(?,?)", (tid, att))
            t = e.store.ticket(tid)
            if t["status"] == "doing" and t["run_id"] == rid:
                e._close(db, t, "cancelled" if p.get("cancelled") else "done" if code == 0 else "dropped", result, "@engine")
        e.event("run.ended", run=rid, module=AWAIT_ADDR, ticket=tid, exit_code=code)
        e._changed()

    def uses_claude(self, mid, run):
        """claude를 띄우는 모듈인가 — 에이전트 모듈 템플릿이고 agent.toml backend가 claude(기본)이거나
        [backends]에 claude가 있으면(issue #247·#320). 스크립트 모듈·다른 백엔드만 쓰는 모듈은 기기 전체 Claude 세션 상한에 들지 않는다."""
        if "taskforce.sdk.agent_module" not in run["command"]:
            return False
        try:
            with open(os.path.join(self.e.home(mid), "agent.toml"), "rb") as f:
                conf = tomllib.load(f)
            return "claude" in (conf.get("backend", "claude"), *(conf.get("backends") or {}).values())
        except (OSError, tomllib.TOMLDecodeError):
            return True

    def claude_free(self):
        """기기 전체 Claude 세션 상한에서 이 엔진이 더 띄워도 되는 수 — 다른 프로세스(다른 인스턴스 등)가 잡은 슬롯과
        내 claude 실행(아직 슬롯을 안 잡았어도)을 뺀다. 마지막 관문은 SDK의 슬롯 잡기다(issue #247)."""
        mine = {p["proc"].pid for p in self.procs.values()}
        others = sum(1 for pid in claude_sdk.held_slots() if pid not in mine)
        return claude_sdk.max_sessions() - others - sum(1 for p in self.procs.values() if p.get("claude"))

    def shutdown(self, grace=5.0):
        """모듈 프로세스 그룹에 SIGTERM → grace초 안에 안 끝나면 SIGKILL(issue #24)."""
        alive = [p["proc"] for p in self.procs.values() if p["proc"].poll() is None]
        for proc in alive:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.monotonic() + grace
        for proc in alive:
            try:
                proc.wait(timeout=max(0.0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        for proc in alive:
            try:
                os.killpg(proc.pid, signal.SIGKILL)  # 리더가 끝났어도 그룹에 남은 손자까지
            except (ProcessLookupError, PermissionError):
                pass
