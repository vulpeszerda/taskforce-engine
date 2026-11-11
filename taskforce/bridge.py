"""연결부 — 안쪽 층(재귀)을 품은 모듈의 실행 진입점(INTERFACE 8·8-1절, ENGINE 9절).

바깥 엔진에게는 평범한 daemon 모듈이고, 안쪽 엔진에게는 "바깥(@outer)"이다.
  아래로: 바깥 T(M3 받음) → take(이 실행이 쥠) → 안쪽 Leader inbox에 거울 T′ (trace 그대로)
          T′가 끝나면 → 바깥 T를 같은 결과로 done/drop
          바깥에서 T가 취소(요청)되면 → 안쪽 T′ cancel
  위로:   안쪽 @up(Leader) · @up:AU(AU) 티켓 U → 바깥에 M3가 보낸 decision/report D
          (U가 기다리게 한 T′의 바깥 원본 T에 D를 블로커로 건다)
          D가 끝나면 → 안쪽 U를 같은 결과로 done/drop → T′의 블로커가 풀림
  생존:   바깥 API를 계속 부르는 것 자체가 생존 신호. 안쪽 하트비트는 같은 프로세스에서.

설정: 모듈 루트의 inner.toml
  modules = ["inner/Leader/module.toml", ...]   # 안쪽 층에 등록할 모듈들(모듈 루트 기준)
  leader = "Leader"                             # 안쪽 Leader ID (기본 Leader)
  auditor = "AU"                                # 안쪽 AU ID (기본 AU)
  outer_leader = "/Leader"                      # 안쪽 @up이 바깥에서 향할 주소(바깥 Leader)
  outer_auditor = "/AU"                         # 안쪽 @up:AU가 바깥에서 향할 주소(바깥 AU)
"""
import json
import os
import sys
import threading
import time
import tomllib

from .client import APIError, Client
from .core import TERMINAL, Engine
from .server import Service


def _load_cfg(root):
    p = os.path.join(root, "inner.toml")
    with open(p, "rb") as f:
        return tomllib.load(f)


class Bridge:
    def __init__(self, outer, inner_engine, cfg):
        self.o = outer
        self.e = inner_engine
        self.leader = "/" + cfg.get("leader", "Leader")
        self.outer_leader = cfg.get("outer_leader", "/Leader")
        self.outer_auditor = cfg.get("outer_auditor", "/AU")

    # --- 아래로 ---
    def pull_down(self):
        while True:
            t = self.o.call("next")
            if not t:
                return
            self.o.call("take", id=t["id"])
            mirror = self.e.store.db.execute("SELECT id FROM tickets WHERE mirror_of=?", (t["id"],)).fetchone()
            if mirror:
                continue  # 블로커가 풀려 다시 꺼낸 것 — 안쪽 거울은 이미 있다
            self.e.send("@outer", self.leader, t["kind"], t["body"], title=t["title"], data=t["data"],
                        priority=t["priority"], mirror_of=t["id"], trace=t["trace"])

    def push_results(self):
        rows = self.e.store.db.execute(
            "SELECT id, status, result, mirror_of FROM tickets WHERE mirror_of IS NOT NULL AND from_addr='@outer' "
            "AND status IN ('done','dropped','cancelled')").fetchall()
        for r in rows:
            if self.e.store.meta_get(f"synced:{r['id']}", False):
                continue
            outer = self.o.call("get", id=r["mirror_of"])
            if outer["status"] == "paused":  # 바깥이 멈춘 동안은 끝낼 수 없다 — 다시 진행되면 넘긴다(issue #384)
                continue
            if outer["status"] not in TERMINAL:
                if outer["status"] == "todo":
                    self.o.call("take", id=outer["id"])
                if r["status"] == "done":
                    self.o.call("done", id=outer["id"], result=r["result"] or "")
                else:
                    self.o.call("drop", id=outer["id"], reason=r["result"] or r["status"])
            with self.e.store.tx():
                self.e.store.meta_set(f"synced:{r['id']}", True)

    def pass_cancels(self):
        rows = self.e.store.db.execute(
            "SELECT id, status, mirror_of FROM tickets WHERE mirror_of IS NOT NULL AND from_addr='@outer' "
            "AND status IN ('todo','doing','paused')").fetchall()
        for r in rows:
            outer = self.o.call("get", id=r["mirror_of"])
            asked = outer["status"] == "cancelled" or any(l["type"] == "cancel_request" for l in outer["log"])
            if asked and not self.e.store.meta_get(f"cancel:{r['id']}", False):
                self.e.cancel("@outer", r["id"], "바깥에서 취소")
                with self.e.store.tx():
                    self.e.store.meta_set(f"cancel:{r['id']}", True)
                continue
            # 멈춤도 거울(issue #384) — 바깥이 멈추면 안쪽도(하위 티켓까지), 다시 진행되면 고친 글을 옮겨 안쪽도
            if outer["status"] == "paused" and r["status"] != "paused":
                self.e.pause_ticket("@outer", r["id"], "바깥에서 멈춤")
                with self.e.store.tx():
                    self.e.store.meta_set(f"pause:{r['id']}", True)
            elif outer["status"] != "paused" and r["status"] == "paused" and self.e.store.meta_get(f"pause:{r['id']}", False):
                inner = self.e.store.ticket_full(r["id"])
                changed = {k: outer[k] for k in ("title", "body", "data", "priority") if outer[k] != inner[k]}
                if changed:
                    self.e.edit("@outer", r["id"], **changed)
                self.e.resume_ticket("@outer", r["id"], "바깥에서 다시 진행")
                with self.e.store.tx():
                    self.e.store.meta_set(f"pause:{r['id']}", False)

    # --- 위로 ---
    def push_up(self):
        rows = self.e.store.db.execute(
            "SELECT * FROM tickets WHERE to_addr IN ('@up','@up:AU') AND status='todo' AND mirror_of IS NULL").fetchall()
        for u in rows:
            waiting = self.e.store.db.execute(
                "SELECT t.mirror_of FROM blockers b JOIN tickets t ON t.id=b.ticket_id "
                "WHERE b.blocker_id=? AND t.mirror_of IS NOT NULL LIMIT 1", (u["id"],)).fetchone()
            # 바깥에서는 이 모듈(M3)이 바깥 Leader(@up) 또는 바깥 AU(@up:AU)에게 보낸 티켓이다
            to = self.outer_auditor if u["to_addr"] == "@up:AU" else self.outer_leader
            blocks = waiting["mirror_of"] if waiting and u["to_addr"] == "@up" else None
            if blocks and self.o.call("get", id=blocks)["status"] in TERMINAL:
                blocks = None
            d = self.o.call("send", to=to, kind=u["kind"], title=u["title"], body=u["body"],
                            data=json.loads(u["data"]), priority=u["priority"], blocks=blocks)
            with self.e.store.tx() as db:
                db.execute("UPDATE tickets SET mirror_of=? WHERE id=?", (d, u["id"]))
            self.e.event("ticket.changed", ticket=u["id"], by="@engine", fields={"mirrored_up": d})

    def pull_answers(self):
        rows = self.e.store.db.execute(
            "SELECT id, mirror_of FROM tickets WHERE to_addr IN ('@up','@up:AU') AND status='todo' "
            "AND mirror_of IS NOT NULL").fetchall()
        for u in rows:
            d = self.o.call("get", id=u["mirror_of"])
            if d["status"] == "done":
                self.e.done("@outer", u["id"], d["result"] or "")
            elif d["status"] in ("dropped", "cancelled"):
                self.e.drop("@outer", u["id"], d["result"] or d["status"])

    def pull_rules(self, every=10.0):
        """바깥에서 이 모듈 기준으로 쌓인 규칙을 안쪽 층에 내려 준다 — 중첩이 깊어도 같은 규칙을 따른다(issue #21·#54).
        이어받은 규칙 = 바깥 층의 규칙 + 이 모듈의 R&R + 이 모듈의 규칙. 이 모듈의 목표는 안쪽 Leader의 기본 목표."""
        now = time.monotonic()
        if now - getattr(self, "_rules_at", -every) < every:
            return
        self._rules_at = now
        r = self.o.call("rules")
        self.e.set_inherited_rules(r.get("inheritable", r["text"]))  # 옛 바깥 엔진은 inheritable이 없다
        self.e.set_inherited_goals(r.get("goals", ""))

    def sync(self):
        self.pull_rules()
        for step in (self.pull_down, self.pass_cancels, self.push_up, self.pull_answers, self.push_results):
            with self.e.lock:  # 안쪽 엔진 스레드와 섞이지 않게
                step()


def main():
    root = os.environ.get("TF_MODULE_ROOT") or os.getcwd()
    home = os.environ["TF_HOME"]
    cfg = _load_cfg(root)
    outer = Client()
    inner_dir = os.path.join(home, "inner")
    layer = os.environ.get("TF_LAYER", "/").rstrip("/") + os.environ.get("TF_ADDR", "/inner")
    # 안쪽 층은 바깥 티켓을 안쪽 Leader가 받는 구성이라 역할을 그대로 둔다(full, issue #331)
    e = Engine.init(inner_dir, layer=layer, profile="full") if not os.path.exists(os.path.join(inner_dir, ".taskforce", "config.toml")) \
        else Engine(inner_dir)
    for m in cfg.get("modules", []):
        e.register(os.path.join(root, m))
    # 안쪽 모듈은 바깥 토큰을 보지 못한다 — 실행기가 TF_* 를 지우고 안쪽 값으로 채운다
    svc = Service(e)
    stop = threading.Event()
    th = threading.Thread(target=svc.serve, kwargs={"beat": float(cfg.get("beat", 1.0)), "until": stop.is_set},
                          daemon=True)
    th.start()
    b = Bridge(outer, e, cfg)
    interval = float(cfg.get("sync", 0.5))
    try:
        while True:
            try:
                b.sync()
            except APIError as ex:
                print(json.dumps({"bridge_error": str(ex)}, ensure_ascii=False), file=sys.stderr)
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        svc._changed()
        th.join(5)


if __name__ == "__main__":
    main()
