"""엔진 사건 훅(issue #38·#45) — 관찰 기록에 남는 사건을 바깥 프로그램(명령·URL)에 전달한다.

엔진은 판단하지 않는다(T-0069) — 훅은 "이런 일이 있었다"를 전달만 한다.
엔진을 막지 않는다: 훅마다 따로 도는 스레드가 순서대로 부르고, 시간 제한을 넘기거나 실패하면
관찰 기록에 hook.failed만 남긴다. 연속으로 실패하면 잠시 쉬고 hook.paused를 남긴다(issue #45).
설정은 층 설정(config.toml)의 [[hooks]] — 사람만 바꾼다.
"""
import json
import queue
import subprocess
import threading
import time
import urllib.request

from . import manifest as mf

DEFAULT_TIMEOUT = 5.0
QUEUE_MAX = 1000  # 훅 하나가 밀려도 메모리가 끝없이 늘지 않게 — 넘치면 버리고 hook.failed
FAIL_LIMIT = 5      # 같은 훅이 연속 이만큼 실패하면 쉰다
PAUSE_FIRST = 60.0  # 처음 쉬는 시간(초) — 다시 쉴 때마다 두 배, PAUSE_MAX까지
PAUSE_MAX = 3600.0


def match(prefixes, type_):
    """사건 type이 앞부분 목록 중 하나와 맞는지. "*"는 모든 사건."""
    return any(p == "*" or type_.startswith(p) for p in prefixes)


def parse(specs):
    """config.toml의 [[hooks]] 목록을 검사해 정리한다. 잘못된 설정은 ValueError(엔진이 뜰 때 알린다)."""
    out = []
    for i, h in enumerate(specs or []):
        if not isinstance(h, dict):
            raise ValueError(f"hooks[{i}]는 표([[hooks]])여야 해요")
        on = h.get("on")
        if isinstance(on, str):
            on = [on]
        if not on or not all(isinstance(p, str) and p for p in on):
            raise ValueError(f"hooks[{i}].on은 관찰 기록 type 앞부분의 목록이어야 해요(모든 사건은 \"*\")")
        cmd, url = h.get("command"), h.get("url")
        if (cmd is None) == (url is None):
            raise ValueError(f"hooks[{i}]에는 command와 url 중 하나만 있어야 해요")
        if cmd is not None and (not isinstance(cmd, list) or not cmd or not all(isinstance(a, str) for a in cmd)):
            raise ValueError(f"hooks[{i}].command는 문자열 목록이어야 해요")
        if url is not None and (not isinstance(url, str) or not url.startswith(("http://", "https://"))):
            raise ValueError(f"hooks[{i}].url은 http(s) 주소여야 해요")
        t = h.get("timeout", DEFAULT_TIMEOUT)
        timeout = mf.parse_duration(t) if isinstance(t, str) else float(t)
        out.append({"index": i, "on": list(on), "command": cmd, "url": url, "timeout": timeout})
    return out


class Hooks:
    def __init__(self, specs, cwd, on_fail, on_pause=None, on_resume=None, clock=time.monotonic):
        """specs = parse() 결과, cwd = 명령을 실행할 디렉터리(프로젝트), on_fail(hook, ev, reason),
        on_pause(hook, failures, seconds) · on_resume(hook, skipped) — 연속 실패로 쉬기 시작할 때·다시 보낼 때."""
        self.specs = specs
        self.cwd = cwd
        self.on_fail = on_fail
        self.on_pause = on_pause or (lambda h, n, s: None)
        self.on_resume = on_resume or (lambda h, n: None)
        self.clock = clock
        self.fail_limit, self.pause_first, self.pause_max = FAIL_LIMIT, PAUSE_FIRST, PAUSE_MAX
        self._queues = {}
        # 훅마다: 연속 실패 수, 쉬는 끝 시각, 쉰 횟수(다시 쉴수록 길게), 쉬는 동안 건너뛴 사건 수
        self._state = {h["index"]: {"fails": 0, "until": 0.0, "pauses": 0, "skipped": 0} for h in specs}
        self._lock = threading.Lock()

    def wants(self, type_):
        # hook.* 사건은 훅으로 보내지 않는다 — 실패한 훅이 자기 실패를 다시 받아 끝없이 도는 일을 막는다
        return not type_.startswith("hook.") and any(match(h["on"], type_) for h in self.specs)

    def dispatch(self, ev):
        """맞는 훅마다 줄에 넣기만 한다(곧바로 돌아옴). 쉬는 중인 훅에는 넣지 않고 건너뛴 수만 센다."""
        if ev.get("type", "").startswith("hook."):
            return
        for h in self.specs:
            if not match(h["on"], ev["type"]):
                continue
            with self._lock:
                st = self._state[h["index"]]
                if st["until"] and self.clock() < st["until"]:
                    st["skipped"] += 1
                    continue
            try:
                self._queue(h).put_nowait(ev)
            except queue.Full:
                self.on_fail(h, ev, f"대기 줄이 가득 찼어요({QUEUE_MAX}건) — 이 사건은 버렸어요")

    def _queue(self, h):
        with self._lock:
            q = self._queues.get(h["index"])
            if q is None:
                q = self._queues[h["index"]] = queue.Queue(QUEUE_MAX)
                threading.Thread(target=self._worker, args=(h, q), name=f"hook-{h['index']}", daemon=True).start()
            return q

    def _worker(self, h, q):
        st = self._state[h["index"]]
        while True:
            ev = q.get()
            with self._lock:
                if st["until"] and self.clock() < st["until"]:  # 쉬기 전에 줄에 들어와 있던 사건
                    st["skipped"] += 1
                    continue
                resumed = None
                if st["until"]:  # 쉬는 시간이 끝났다 — 이 사건부터 다시 보낸다
                    resumed, st["until"], st["skipped"] = st["skipped"], 0.0, 0
            if resumed is not None:
                self._safe(self.on_resume, h, resumed)
            try:
                self._deliver(h, ev)
            except Exception as e:  # 훅이 무엇을 하든 엔진은 기록만 남기고 계속한다
                self._safe(self.on_fail, h, ev, _reason(e, h))
                with self._lock:
                    st["fails"] += 1
                    pause = None
                    if st["fails"] >= self.fail_limit:
                        pause = min(self.pause_first * (2 ** st["pauses"]), self.pause_max)
                        n, st["fails"], st["pauses"] = st["fails"], 0, st["pauses"] + 1
                        st["until"] = self.clock() + pause
                if pause is not None:
                    self._safe(self.on_pause, h, n, pause)
            else:
                with self._lock:
                    st["fails"] = st["pauses"] = 0

    @staticmethod
    def _safe(fn, *args):
        try:
            fn(*args)
        except Exception:
            pass

    def _deliver(self, h, ev):
        data = json.dumps(ev, ensure_ascii=False).encode("utf-8")
        if h["command"]:
            r = subprocess.run(h["command"], input=data + b"\n", cwd=self.cwd, timeout=h["timeout"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if r.returncode != 0:
                err = r.stderr.decode("utf-8", "replace").strip()[-200:]
                raise RuntimeError(f"종료 코드 {r.returncode}" + (f": {err}" if err else ""))
        else:
            req = urllib.request.Request(h["url"], data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=h["timeout"]) as resp:
                resp.read()


def _reason(e, h):
    if isinstance(e, subprocess.TimeoutExpired) or isinstance(e, TimeoutError) or "timed out" in str(e):
        return f"시간 제한 {h['timeout']:g}초를 넘겼어요"
    return f"{type(e).__name__}: {e}"[:300]
