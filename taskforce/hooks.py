"""티켓 훅(issue #38) — 관찰 기록에 남는 사건을 바깥 프로그램(명령·URL)에 전달한다.

엔진은 판단하지 않는다(T-0069) — 훅은 "이런 일이 있었다"를 전달만 한다.
엔진을 막지 않는다: 훅마다 따로 도는 스레드가 순서대로 부르고, 시간 제한을 넘기거나 실패하면
관찰 기록에 hook.failed만 남긴다. 설정은 층 설정(config.toml)의 [[hooks]] — 사람만 바꾼다.
"""
import json
import queue
import subprocess
import threading
import urllib.request

from . import manifest as mf

DEFAULT_TIMEOUT = 5.0
QUEUE_MAX = 1000  # 훅 하나가 밀려도 메모리가 끝없이 늘지 않게 — 넘치면 버리고 hook.failed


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
            raise ValueError(f"hooks[{i}].on은 관찰 기록 type 앞부분의 목록이어야 해요")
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
    def __init__(self, specs, cwd, on_fail):
        """specs = parse() 결과, cwd = 명령을 실행할 디렉터리(프로젝트), on_fail(hook, ev, reason)."""
        self.specs = specs
        self.cwd = cwd
        self.on_fail = on_fail
        self._queues = {}
        self._lock = threading.Lock()

    def wants(self, type_):
        # hook.* 사건은 훅으로 보내지 않는다 — 실패한 훅이 자기 실패를 다시 받아 끝없이 도는 일을 막는다
        return not type_.startswith("hook.") and any(self._match(h, type_) for h in self.specs)

    @staticmethod
    def _match(h, type_):
        return any(type_.startswith(p) for p in h["on"])

    def dispatch(self, ev):
        """맞는 훅마다 줄에 넣기만 한다(곧바로 돌아옴)."""
        if ev.get("type", "").startswith("hook."):
            return
        for h in self.specs:
            if not self._match(h, ev["type"]):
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
        while True:
            ev = q.get()
            try:
                self._deliver(h, ev)
            except Exception as e:  # 훅이 무엇을 하든 엔진은 기록만 남기고 계속한다
                try:
                    self.on_fail(h, ev, _reason(e, h))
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
