"""headless claude 러너(OPERATIONS D7) — 이크란 방식 + 격리 + 멈춤 감지 + 사용량 수집.

격리(2026-10-28 실측): `--setting-sources ""`를 주면 상위 폴더 CLAUDE.md·사용자 전역 설정을 읽지 않는다
(대조: 옵션 없이 돌리면 상위 CLAUDE.md의 지시가 섞인다). `--bare`는 구독 인증(OAuth)을 못 써서 쓰지 않는다.
"""
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

ISOLATION = ["--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"]
DEFAULT_TOOLS = ["Bash(tf:*)", "Read", "Write", "Edit", "Glob", "Grep"]


@dataclass
class AgentResult:
    text: str = ""
    ok: bool = False
    stalled: bool = False
    exit_code: int | None = None
    usage: dict = field(default_factory=dict)
    error: str = ""
    failure: str | None = None  # 실패 종류(issue #46): quota·auth·network·stall·crash·other, 성공이면 None
    retry_after: float | None = None  # 한도가 풀릴 때까지 남은 초 — 메시지에서 알 수 있을 때만(issue #48)


FAILURE_KINDS = ("quota", "auth", "network", "stall", "crash", "other")
TEMPFAIL_KINDS = ("quota", "auth", "network")  # 일 자체가 아니라 환경 문제 — 모듈은 종료 코드 75로 끝낸다(issue #48)
_RESET_EPOCH = re.compile(r"limit reached\|(\d{9,11})")  # claude CLI: "Claude AI usage limit reached|<풀리는 epoch초>"
_RETRY_SECS = re.compile(r"retry[- _]after[\"':= ]+(\d+(?:\.\d+)?)")


def retry_after(text, now=None):
    """에러 글에 한도가 풀리는 때가 있으면 남은 초, 없으면 None. 모르면 엔진이 1분부터 두 배씩 쉰다."""
    text = (text or "").lower()
    if m := _RESET_EPOCH.search(text):
        left = int(m.group(1)) - (time.time() if now is None else now)
        return float(max(1, int(left))) if left > 0 else None
    if m := _RETRY_SECS.search(text):
        return float(m.group(1)) or None
    return None
_PATTERNS = (  # 에러 글에서 찾는 말(소문자) — 앞에서부터 처음 맞는 종류
    ("quota", ("usage limit", "rate limit", "rate_limit", "quota", "credit balance", "limit reached", "session limit", "429",
               "overloaded", "too many requests")),
    ("auth", ("authenticat", "unauthorized", "forbidden", "api key", "oauth", "not logged in", "/login",
              "invalid x-api-key")),
    ("network", ("network", "econnreset", "econnrefused", "enotfound", "etimedout", "socket hang up",
                 "fetch failed", "connection", "timed out", "dns")),
)


def classify(res):
    """실패한 실행의 종류를 나눈다(issue #46). 엔진은 이 값을 스레드·run.ended에 그대로 옮긴다(판단은 SDK 몫)."""
    if res.ok:
        return None
    if res.stalled:
        return "stall"
    text = (res.error or res.text or "").lower()
    for kind, words in _PATTERNS:
        if any(w in text for w in words):
            return kind
    if res.exit_code is None or res.exit_code < 0 or (res.exit_code != 0 and not res.text):
        return "crash"  # 결과 줄 없이 죽음(시그널 포함)
    return "other"


def _env():
    """구독 인증을 쓰도록 CLAUDE*·ANTHROPIC* 환경변수를 지운다. TF_*는 남긴다(에이전트가 tf를 부른다)."""
    env = {k: v for k, v in os.environ.items() if not (k.startswith("CLAUDE") or k.startswith("ANTHROPIC"))}
    shim = tempfile.mkdtemp(prefix="tf-bin-")
    pkg_parent = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(shim, "tf"), "w") as f:
        f.write(f'#!/bin/sh\nPYTHONPATH="{pkg_parent}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" -m taskforce.tf "$@"\n')
    os.chmod(os.path.join(shim, "tf"), 0o755)
    env["PATH"] = shim + os.pathsep + env.get("PATH", "")
    return env, shim


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              claude="claude"):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다."""
    exe = shutil.which(claude)
    if not exe:
        return AgentResult(error="claude CLI가 없어요", failure="crash")
    cmd = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits",
           *ISOLATION, "--allowedTools", *(allowed_tools or DEFAULT_TOOLS)]
    if system_prompt:
        cmd += ["--append-system-prompt", system_prompt]
    if model:
        cmd += ["--model", model]
    env, shim = _env()
    res = AgentResult()
    proc = subprocess.Popen(cmd, cwd=cwd or os.getcwd(), env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    old = _on_terminate()
    buf = b""
    last = time.monotonic()
    try:
        while True:
            r, _, _ = select.select([proc.stdout], [], [], 1.0)
            if r:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                last = time.monotonic()
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    _consume(line, res)
            elif proc.poll() is not None:
                break
            if time.monotonic() - last > stall_timeout:
                res.stalled = True
                os.killpg(proc.pid, signal.SIGKILL)
                break
        if buf.strip():
            _consume(buf, res)
        res.exit_code = proc.wait()
        if not res.ok and not res.error:
            err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
            res.error = (res.text + ("\n" + err if err else "") if res.text else err)[-2000:]
            if res.stalled:
                res.error = (f"{stall_timeout:g}초 동안 출력이 없어 멈춘 것으로 보고 끊었어요\n" + res.error).strip()[:2000]
        res.failure = classify(res)
        if res.failure == "quota":
            res.retry_after = retry_after(res.error or res.text)
    finally:
        if proc.poll() is None:
            _kill_group(proc)
        for sig, h in old.items():
            signal.signal(sig, h)
        shutil.rmtree(shim, ignore_errors=True)
    return res


def _on_terminate():
    """claude는 따로 세션(start_new_session)이라 모듈 그룹을 죽여도 남는다. 모듈이 SIGTERM·SIGHUP을 받으면
    SystemExit로 빠져나가 finally에서 claude 그룹까지 정리한다(issue #24). 메인 스레드에서만 걸 수 있다."""
    if threading.current_thread() is not threading.main_thread():
        return {}

    def _exit(signum, frame):
        raise SystemExit(128 + signum)

    return {sig: signal.signal(sig, _exit) for sig in (signal.SIGTERM, signal.SIGHUP)}


def _kill_group(proc, grace=3.0):
    """claude 그룹에 SIGTERM → grace초 뒤 SIGKILL(리더가 끝났어도 그룹에 남은 셸들까지)."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def _consume(line, res):
    try:
        ev = json.loads(line)
    except ValueError:
        return
    if ev.get("type") == "result":
        res.text = ev.get("result") or ""
        res.ok = not ev.get("is_error", False)
        u = ev.get("usage") or {}
        res.usage = {"agent": "claude", "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens"),
                     "cache_read_input_tokens": u.get("cache_read_input_tokens"), "cost_usd": ev.get("total_cost_usd"),
                     "turns": ev.get("num_turns")}
