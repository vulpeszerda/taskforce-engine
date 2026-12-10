"""headless claude 러너(OPERATIONS D7) — 이크란 방식 + 격리 + 멈춤 감지 + 사용량 수집.

격리(2026-10-28 실측): `--setting-sources ""`를 주면 상위 폴더 CLAUDE.md·사용자 전역 설정을 읽지 않는다
(대조: 옵션 없이 돌리면 상위 CLAUDE.md의 지시가 섞인다). `--bare`는 구독 인증(OAuth)을 못 써서 쓰지 않는다.
모듈 홈에 `skills/`가 있을 때의 격리는 `skill_args`가 정한다(issue #210·#229).
"""
import fcntl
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
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ISOLATION = ["--setting-sources", "", "--strict-mcp-config"]
NO_SESSION = ["--no-session-persistence"]  # 이어 붙일 수 있는 실행(persist)만 세션을 남긴다(issue #259)
DEFAULT_TOOLS = ["Bash(tf:*)", "Read", "Write", "Edit", "Glob", "Grep"]
# Read와 Bash를 허락한 목록에 늘 더하는 명령(issue #418·#424) — 읽기 전용 명령과 홈 tools/ 스크립트(#193이 만들라는 것).
# 쓰기(`sort -o`)·네트워크·아무거나 돌리는 꼴은 넣지 않는다. 홈 스크립트는 모듈이 고치는 홈 코드라 [gates]처럼 돌려도 되고,
# 홈 git의 add·commit은 tf guide가 권한다(issue #446).
# `X:*`는 "X 뒤에 공백이나 끝"만 맞는다 — `python3 tools/:*`는 `python3 tools/a.py`를 못 맞혀서 `*`를 붙여 쓴다(issue #446)
# 가운데 `*`가 있으면 `:*`는 접두 꼴이 아니라 글자 `:` 뒤 아무 글자다 — `git -C * log:*`는 아무것도 못 맞혔다(실측, issue #518).
# 그래서 `git -C`는 인자 없는 꼴과 `… *` 꼴을 따로 둔다(`log *`는 `log`만 쓴 명령을 못 맞힌다).
GIT_C_READ = [f"Bash(git -C * {c}{a})" for c in ("log", "show", "status", "diff") for a in ("", " *")]
# 가운데 `*`는 공백을 넘어 아무 글자나 맞혀서 위 허용은 `git -C /a commit -m "fix log"`도 맞힌다.
# 그래서 쓰기 서브커맨드와 git 전역 옵션(`-c core.fsmonitor=<명령>`이면 아무 명령이나 돈다, 실측)을 거부로 막는다.
# 거부가 허용보다 앞선다. 읽기 인자에 같은 단어가 들면 막히지만 안전한 쪽으로 틀린다.
GIT_WRITE = ("add", "am", "apply", "bisect", "branch", "checkout", "cherry-pick", "clean", "clone", "commit", "config",
             "fetch", "filter-branch", "gc", "init", "merge", "mv", "notes", "prune", "pull", "push", "rebase", "reflog",
             "remote", "replace", "reset", "restore", "revert", "rm", "stash", "submodule", "switch", "symbolic-ref",
             "tag", "update-ref", "worktree")
GIT_C_DENY = ["Bash(git -C * -c *)", "Bash(git -C * --config-env*)", "Bash(git -C * --exec-path*)",
              "Bash(git -C * --output*)", *(f"Bash(git -C * {c}{a})" for c in GIT_WRITE for a in ("", " *"))]
# 모듈이 git을 통째로 허락받았으면 거부 목록을 붙이지 않는다 — 거부가 그 허락까지 이겨 작업본 커밋을 막았다(issue #521)
GIT_ALL = ("Bash(git:*)", "Bash(git *)")
READ_ONLY_BASH = ["Bash(ls:*)", "Bash(wc:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(cat:*)", "Bash(diff:*)",
                  "Bash(git log:*)", "Bash(git diff:*)", *GIT_C_READ,
                  "Bash(git add:*)", "Bash(git commit:*)", "Bash(python3 tools/*)"]
SKILLS_DIR = "skills"  # `.claude/` 아래는 Claude Code 보호 경로라 사람 없는 실행이 쓸 수 없다(issue #229)


def skill_args(cwd, tmp):
    """모듈 홈(cwd)의 스킬(skills/)만 켠다(issue #210·#229). → (CLI 인자, 더할 도구)
    - 스킬이 없으면 `--disable-slash-commands`로 모두 끈다(Skill 도구도 안 보임, issue #196).
    - 있으면 tmp에 그 폴더를 가리키는 플러그인(이름 `home`, 스킬은 `home:<이름>`)을 만들어 `--plugin-dir`로 올린다.
      project 소스를 켜면 상위 폴더의 `.claude/skills`까지 섞이지만(2026-10-31 실측), 이 길은 `--setting-sources ""`를
      그대로 둬서 상위·홈의 CLAUDE.md·rules·설정·스킬을 읽지 않는다."""
    skills = os.path.join(cwd, SKILLS_DIR)
    if not os.path.isdir(skills):
        return ["--disable-slash-commands"], []
    plugin = os.path.join(tmp, "home-skills")
    os.makedirs(os.path.join(plugin, ".claude-plugin"))
    with open(os.path.join(plugin, ".claude-plugin", "plugin.json"), "w") as f:
        json.dump({"name": "home"}, f)
    os.symlink(os.path.abspath(skills), os.path.join(plugin, "skills"))
    return ["--plugin-dir", plugin], ["Skill"]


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
    rate_limits: dict = field(default_factory=dict)  # 창 종류 → 사용량 상태(rate_limit_event에서 정해 둔 칸만, issue #186)
    tally: "Tally | None" = field(default=None, repr=False)  # 실행 안 도구별 사용량(issue #255) — claude 러너만 채운다
    session_id: str | None = None  # claude 세션 — 이어 붙이기(issue #259)에 쓴다


LARGEST = 5  # usage.largest_results에 남길 큰 도구 결과 수


class Tally:
    """턴마다 오는 usage·tool_use·tool_result로 도구별 호출 수와 늘린 입력 토큰을 센다(issue #255).
    한 턴의 입력 길이 = input + cache_read + cache_creation. 도구 결과가 들어간 뒤 다음 턴 입력이 늘어난 만큼을
    그 사이 결과들에 글자 수 비율로 나눠 준다. 하위 에이전트 줄(parent_tool_use_id)은 대화가 따로라 세지 않는다."""

    def __init__(self):
        self.tools, self.pending, self.results, self.largest = {}, {}, [], []
        self.msg = self.ctx = None

    @staticmethod
    def key(name, inp):
        """도구 이름 — Bash는 명령 첫 단어별로 나눈다(`Bash git`)."""
        if name == "Bash" and isinstance(inp.get("command"), str) and inp["command"].split():
            return f"Bash {os.path.basename(inp['command'].split()[0])}"[:60]
        return str(name)[:60]

    def assistant(self, msg):
        u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        ctx = sum(_num(u.get(k)) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        if msg.get("id") != self.msg and ctx:
            if self.results and self.ctx is not None:
                grown, chars = max(0, ctx - self.ctx), sum(c for _, c in self.results)
                for k, c in self.results:
                    self.tools[k]["added_tokens"] += grown * (c / chars if chars else 1 / len(self.results))
            self.msg, self.ctx, self.results = msg.get("id"), ctx, []
        for c in msg.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                inp = c.get("input") if isinstance(c.get("input"), dict) else {}
                k = self.key(c.get("name"), inp)
                self.tools.setdefault(k, {"calls": 0, "added_tokens": 0.0})["calls"] += 1
                target = next((inp[f] for f in ("file_path", "path", "pattern", "command", "skill", "url")
                               if isinstance(inp.get(f), str)), "")
                self.pending[c.get("id")] = (k, target[:80])

    def user(self, msg):
        for c in msg.get("content") if isinstance(msg.get("content"), list) else []:
            if not (isinstance(c, dict) and c.get("type") == "tool_result" and c.get("tool_use_id") in self.pending):
                continue
            k, target = self.pending.pop(c["tool_use_id"])
            body = c.get("content")
            chars = len(body) if isinstance(body, str) else sum(
                len(x.get("text") or "") for x in body or [] if isinstance(x, dict))
            self.results.append((k, chars))
            self.largest = sorted([*self.largest, {"tool": k, "target": target, "chars": chars}],
                                  key=lambda x: -x["chars"])[:LARGEST]

    def out(self):
        tools = {k: {"calls": v["calls"], "added_tokens": round(v["added_tokens"])}
                 for k, v in sorted(self.tools.items(), key=lambda kv: (-kv[1]["added_tokens"], -kv[1]["calls"], kv[0]))}
        return {"tools": tools, "largest_results": self.largest}


FAILURE_KINDS = ("quota", "auth", "network", "busy", "stall", "crash", "other")
# 일 자체가 아니라 환경 문제 — 모듈은 종료 코드 75로 끝낸다(issue #48). busy = 기기 전체 세션 슬롯이 다 참(issue #247)
TEMPFAIL_KINDS = ("quota", "auth", "network", "busy")
_RESET_EPOCH = re.compile(r"limit reached\|(\d{9,11})")  # claude CLI: "Claude AI usage limit reached|<풀리는 epoch초>"
_RETRY_SECS = re.compile(r"retry[- _]after[\"':= ]+(\d+(?:\.\d+)?)")
# claude CLI: "You've hit your session limit · resets 10:30am (Asia/Seoul)" — 날짜 없이 시각만 있는 형식(issue #149)
_RESET_AT = re.compile(r"resets (\d{1,2})(?::(\d{2}))?\s*([ap]m) \(([^)]+)\)", re.I)
# "You've hit your weekly limit · resets Nov 2 at 7pm (Asia/Seoul)" — 날짜가 있는 형식(issue #238)
_RESET_ON = re.compile(r"resets ([a-z]{3})[a-z]* (\d{1,2}),? at (\d{1,2})(?::(\d{2}))?\s*([ap]m) \(([^)]+)\)", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
# "You've hit your <창 이름> limit" — session·weekly·다음에 올 창 이름 모두 사용량 한도(issue #80·#238)
_HIT_LIMIT = re.compile(r"hit your (?:[\w-]+ ){0,2}limit")
RESET_MARGIN = 60  # 시계 오차 여유(초)


def retry_after(text, now=None):
    """에러 글에 한도가 풀리는 때가 있으면 남은 초, 없으면 None. 모르면 엔진이 1분부터 두 배씩 쉰다."""
    now = time.time() if now is None else now
    if m := _RESET_ON.search(text or ""):
        return _until_date(m, now)
    if m := _RESET_AT.search(text or ""):
        return _until_clock(m, now)
    text = (text or "").lower()
    if m := _RESET_EPOCH.search(text):
        left = int(m.group(1)) - now
        return float(max(1, int(left))) if left > 0 else None
    if m := _RETRY_SECS.search(text):
        return float(m.group(1)) or None
    return None


def _until_clock(m, now):
    """`resets 10:30am (Asia/Seoul)` → 그 시간대에서 now 다음에 오는 그 시각까지 남은 초(+여유). 시간대를 모르면 None."""
    hour, minute, ampm, tz = int(m.group(1)), int(m.group(2) or 0), m.group(3).lower(), m.group(4).strip()
    if not (1 <= hour <= 12 and minute < 60):
        return None
    try:
        zone = ZoneInfo(tz)
    except (ValueError, KeyError, OSError):
        return None
    cur = datetime.fromtimestamp(now, zone)
    at = cur.replace(hour=hour % 12 + (12 if ampm == "pm" else 0), minute=minute, second=0, microsecond=0)
    if at <= cur:
        at += timedelta(days=1)
    return float(int(at.timestamp() - now) + RESET_MARGIN)


def _until_date(m, now):
    """`resets Nov 2 at 7pm (Asia/Seoul)` → 연도가 없으니 그 시간대에서 now 다음에 오는 그 날짜·시각까지(+여유). 못 읽으면 None."""
    mon, day = m.group(1).lower(), int(m.group(2))
    hour, minute, ampm, tz = int(m.group(3)), int(m.group(4) or 0), m.group(5).lower(), m.group(6).strip()
    if mon not in _MONTHS or not (1 <= hour <= 12 and minute < 60):
        return None
    try:
        zone = ZoneInfo(tz)
    except (ValueError, KeyError, OSError):
        return None
    cur = datetime.fromtimestamp(now, zone)
    for year in (cur.year, cur.year + 1):
        try:
            at = datetime(year, _MONTHS.index(mon) + 1, day, hour % 12 + (12 if ampm == "pm" else 0), minute, tzinfo=zone)
        except ValueError:  # 없는 날짜(예: Feb 30)
            return None
        if at > cur:
            return float(int(at.timestamp() - now) + RESET_MARGIN)
    return None


def quota_path():
    """사용량 한도 공용 파일 — 사용자 단위라 같은 claude 계정을 쓰는 모든 모듈·인스턴스가 함께 본다(issue #149)."""
    return os.environ.get("TASKFORCE_CLAUDE_QUOTA") or os.path.expanduser("~/.cache/taskforce/claude-quota.json")


def quota_left(now=None):
    """공용 파일의 한도가 아직 안 풀렸으면 (남은 초, 원문), 아니면 None. 파일이 없거나 깨졌으면 무시한다."""
    try:
        with open(quota_path()) as f:
            q = json.load(f)
        left = float(q["until"]) - (time.time() if now is None else now)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return (left, str(q.get("seen", ""))) if left > 0 else None


def _save_quota(until, seen):
    """한도가 풀리는 시각을 공용 파일에 원자적으로(임시 파일 → rename) 남긴다. 실패해도 실행 결과는 그대로다."""
    path = quota_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".claude-quota-")
        with os.fdopen(fd, "w") as f:
            json.dump({"until": until, "seen": seen[-300:]}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass


DEFAULT_SESSIONS = 10  # 기기 전체 Claude 세션 상한 기본값(issue #247)
SLOT_RETRY = 30  # 슬롯이 다 차서 못 띄웠을 때 쉬는 초 — 실패로 세지 않는다


def slots_dir():
    """Claude 세션 슬롯 폴더 — 사용자 단위라 이 기기의 모든 tf 인스턴스가 한 상한을 나눠 쓴다(issue #247).
    `<i>.lock` 파일을 flock으로 잡는다. 잡은 프로세스가 죽으면 잠금이 저절로 풀린다."""
    return os.environ.get("TASKFORCE_CLAUDE_SLOTS") or os.path.expanduser("~/.cache/taskforce/claude-slots")


def max_sessions():
    """상한 — 슬롯 폴더의 config.toml `max`(사람이 이 한 곳에서 바꾼다). 없거나 잘못되면 10."""
    try:
        with open(os.path.join(slots_dir(), "config.toml"), "rb") as f:
            n = tomllib.load(f).get("max", DEFAULT_SESSIONS)
    except (OSError, tomllib.TOMLDecodeError):
        return DEFAULT_SESSIONS
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else DEFAULT_SESSIONS


def take_slot():
    """빈 슬롯 하나를 잡아 열린 파일을 돌려준다(닫으면 풀린다). 다 찼으면 None.
    잡은 파일에는 이 프로세스의 pid를 적는다 — 엔진이 자기 실행이 잡은 슬롯을 가려낸다."""
    d = slots_dir()
    os.makedirs(d, exist_ok=True)
    for i in range(max_sessions()):
        f = open(os.path.join(d, f"{i}.lock"), "a+")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            continue
        f.truncate(0)
        f.write(str(os.getpid()))
        f.flush()
        return f
    return None


def held_slots():
    """지금 잡혀 있는 슬롯마다 잡은 pid(못 읽으면 None)의 목록 — 엔진이 띄우기 전에 빈 자리를 센다."""
    out = []
    for i in range(max_sessions()):
        try:
            f = open(os.path.join(slots_dir(), f"{i}.lock"))
        except OSError:
            continue  # 파일이 없으면 아직 아무도 안 쓴 빈 슬롯
        with f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
                continue
            except OSError:
                pass
            try:
                out.append(int(f.read().strip()))
            except ValueError:
                out.append(None)
    return out


def usage_path():
    """사용량 상태 공용 파일 — 한도 파일과 따로 둔다(여러 모듈이 동시에 써서 until을 덮어쓰지 않게, issue #186)."""
    return os.environ.get("TASKFORCE_CLAUDE_USAGE") or os.path.expanduser("~/.cache/taskforce/claude-usage.json")


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _rate_limit(ev, now=None):
    """rate_limit_event 줄에서 정해 둔 칸만 추린다 — 원문은 남기지 않는다. 창 종류를 모르면 None."""
    info = ev.get("rate_limit_info")
    info = info if isinstance(info, dict) else ev
    kind = info.get("rateLimitType")
    if not isinstance(kind, str) or not kind:
        return None
    status = info.get("status")
    return {"type": kind[:40], "status": status[:40] if isinstance(status, str) else None,
            "utilization": _num(info.get("utilization")), "resets_at": _num(info.get("resetsAt")),
            "at": time.time() if now is None else now}


def usage_windows():
    """공용 파일의 창별 마지막 사용량 상태(기록 시각 순). 파일이 없거나 깨졌으면 []."""
    try:
        with open(usage_path()) as f:
            w = json.load(f)["windows"]
        return sorted((x for x in w.values() if isinstance(x, dict)), key=lambda x: x.get("at") or 0)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return []


def _save_usage(windows):
    """창별 마지막 값을 공용 파일에 합쳐 원자적으로 남긴다 — 동시에 쓰면 마지막 값이 이긴다. 실패해도 실행 결과는 그대로다."""
    path = usage_path()
    merged = {w["type"]: w for w in usage_windows() if isinstance(w.get("type"), str)}
    merged.update(windows)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".claude-usage-")
        with os.fdopen(fd, "w") as f:
            json.dump({"windows": merged}, f)
        os.replace(tmp, path)
    except OSError:
        pass


def claude_quota(now=None):
    """사람 창구(`taskforce ticket board`)에 보일 사용량 상태 — 창별 마지막 값과 한도가 풀리는 시각(issue #186).
    한도 파일의 seen(에러 원문)은 내보내지 않는다. 둘 다 없으면 None."""
    windows = usage_windows()
    q = quota_left(now)
    limited_until = round((time.time() if now is None else now) + q[0]) if q else None
    if not windows and limited_until is None:
        return None
    return {"windows": windows, "limited_until": limited_until}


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
    if _HIT_LIMIT.search(text):
        return "quota"
    for kind, words in _PATTERNS:
        if any(w in text for w in words):
            return kind
    if res.exit_code is None or res.exit_code < 0 or (res.exit_code != 0 and not res.text):
        return "crash"  # 결과 줄 없이 죽음(시그널 포함)
    return "other"


def _env():
    """구독 인증을 쓰도록 CLAUDE*·ANTHROPIC* 환경변수를 지운다. TF_*는 남긴다(에이전트가 tf를 부른다).
    자동 메모리는 `--setting-sources ""`로 꺼지지 않아 지운 뒤 따로 끈다 — 모듈 기억은 홈 notes/에 둔다(issue #219)."""
    env = {k: v for k, v in os.environ.items() if not (k.startswith("CLAUDE") or k.startswith("ANTHROPIC"))}
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    shim = tempfile.mkdtemp(prefix="tf-bin-")
    pkg_parent = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(shim, "tf"), "w") as f:
        f.write(f'#!/bin/sh\nPYTHONPATH="{pkg_parent}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" -m taskforce.tf "$@"\n')
    os.chmod(os.path.join(shim, "tf"), 0o755)
    env["PATH"] = shim + os.pathsep + env.get("PATH", "")
    return env, shim


READ_TOOLS = ["Read", "Glob", "Grep"]  # 허락 없이 쓰는 읽기 도구 — tools를 안 줘도 늘 보인다


def with_read_only(allowed):
    """allowed_tools는 기본 목록을 대체한다. 이미 Read·Bash를 허락했으면 읽기 전용 명령을 더한다(issue #418)."""
    if "Read" not in allowed or not any(t.startswith("Bash(") for t in allowed):
        return list(allowed)
    return list(dict.fromkeys([*allowed, *READ_ONLY_BASH]))


def visible_tools(allowed_tools, tools=None):
    """claude에 보일 도구(--tools). 도구 설명은 매 턴 다시 읽히니 쓰는 것만 보인다(issue #196).
    tools를 주면 그대로("default"면 전부), 없으면 allowed_tools의 도구 이름 + 읽기 도구 — Agent·웹·지연 도구는 빠진다."""
    if tools:
        return ",".join(tools)
    names = [t.split("(", 1)[0].strip() for t in allowed_tools]
    return ",".join(dict.fromkeys(names + READ_TOOLS))


def run_agent(prompt, system_prompt="", cwd=None, allowed_tools=None, model=None, stall_timeout=600,
              claude="claude", tools=None, persist=False, resume=None, effort=None):
    """에이전트 한 번 실행. stall_timeout초 동안 출력이 없으면 멈춘 것으로 보고 끊는다.
    persist면 세션을 남기고(res.session_id), resume = 이어 붙일 세션 id(issue #259). effort = --effort 단계(issue #432)."""
    if q := quota_left():  # 같은 계정의 다른 모듈·인스턴스가 이미 한도를 봤다 — 띄우지 않고 그 시각까지 쉰다(issue #149)
        return AgentResult(error=f"사용량 한도 중이라 claude를 띄우지 않았어요(공용 한도 파일): {q[1]}", failure="quota",
                           retry_after=float(max(1, int(q[0]))))
    exe = shutil.which(claude)
    if not exe:
        return AgentResult(error="claude CLI가 없어요", failure="crash")
    slot = take_slot()  # 기기 전체 Claude 세션 상한(issue #247) — 끝나면(실패·중단 포함) 닫아서 놓는다
    if slot is None:
        return AgentResult(error=f"이 기기의 Claude 세션 {max_sessions()}개가 다 차서 띄우지 않았어요(슬롯: {slots_dir()})",
                           failure="busy", retry_after=float(SLOT_RETRY))
    with slot:
        return _run(exe, prompt, system_prompt, cwd, allowed_tools, model, stall_timeout, tools, persist, resume, effort)


def _run(exe, prompt, system_prompt, cwd, allowed_tools, model, stall_timeout, tools, persist=False, resume=None,
         effort=None):
    cwd = cwd or os.getcwd()
    env, shim = _env()
    skill, extra = skill_args(cwd, shim)  # 플러그인 폴더도 shim 안에 둬서 끝날 때 같이 지운다
    allowed = [*with_read_only(allowed_tools or DEFAULT_TOOLS), *extra]
    cmd = [exe, "-p", prompt, "--output-format", "stream-json", "--verbose", "--permission-mode", "acceptEdits",
           *ISOLATION, *([] if persist or resume else NO_SESSION), *(["--resume", resume] if resume else []),
           *skill, "--allowedTools", *allowed, "--tools", visible_tools(allowed, tools)]
    if set(GIT_C_READ) & set(allowed) and not set(GIT_ALL) & set(allowed_tools or DEFAULT_TOOLS):  # issue #518·#521
        cmd += ["--disallowedTools", *GIT_C_DENY]
    if system_prompt:
        cmd += ["--append-system-prompt", system_prompt]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    res = AgentResult()
    try:
        stream(cmd, cwd, env, res, _consume, stall_timeout)
        if res.rate_limits:
            _save_usage(res.rate_limits)
        res.failure = classify(res)
        if res.failure == "quota":
            res.retry_after = retry_after(res.error or res.text)
            if res.retry_after:
                _save_quota(time.time() + res.retry_after, (res.error or res.text).strip())
    finally:
        shutil.rmtree(shim, ignore_errors=True)
    return res


def stream(cmd, cwd, env, res, consume, stall_timeout):
    """CLI를 따로 세션으로 띄워 stdout 줄마다 consume(line, res)를 부른다 — 백엔드가 같이 쓴다(issue #236).
    stall_timeout초 동안 출력이 없으면 끊고 res.stalled, 끝나면 res.exit_code와 (실패면) res.error를 채운다."""
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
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
                    consume(line, res)
            elif proc.poll() is not None:
                break
            if time.monotonic() - last > stall_timeout:
                res.stalled = True
                os.killpg(proc.pid, signal.SIGKILL)
                break
        if buf.strip():
            consume(buf, res)
        res.exit_code = proc.wait()
        if not res.ok and not res.error:
            err = (proc.stderr.read() or b"").decode("utf-8", "replace").strip()
            res.error = (res.text + ("\n" + err if err else "") if res.text else err)[-2000:]
            if res.stalled:
                res.error = (f"{stall_timeout:g}초 동안 출력이 없어 멈춘 것으로 보고 끊었어요\n" + res.error).strip()[:2000]
    finally:
        if proc.poll() is None:
            _kill_group(proc)
        for sig, h in old.items():
            signal.signal(sig, h)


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
    if not isinstance(ev, dict):
        return
    if isinstance(ev.get("session_id"), str) and not ev.get("parent_tool_use_id"):
        res.session_id = ev["session_id"]
    if ev.get("type") == "rate_limit_event":
        if w := _rate_limit(ev):
            res.rate_limits[w["type"]] = w
    elif ev.get("type") in ("assistant", "user") and isinstance(ev.get("message"), dict) and not ev.get("parent_tool_use_id"):
        res.tally = res.tally or Tally()
        getattr(res.tally, ev["type"])(ev["message"])
    elif ev.get("type") == "result":
        res.text = ev.get("result") or ""
        res.ok = not ev.get("is_error", False)
        u = ev.get("usage") or {}
        # result는 한 실행에 여러 번 올 수 있다(응답이 나뉨). usage·num_turns는 그 응답 몫이고 total_cost_usd·modelUsage는
        # 세션 누적이다 — 앞 result 몫에 더해 겉 칸도 실행 전체를 담게 한다(issue #480).
        prev = res.usage or {}
        res.usage = {"agent": "claude", "cost_usd": ev.get("total_cost_usd")}
        for k, v in (("input_tokens", u.get("input_tokens")), ("output_tokens", u.get("output_tokens")),
                     ("cache_read_input_tokens", u.get("cache_read_input_tokens")),
                     ("cache_creation_input_tokens", u.get("cache_creation_input_tokens")), ("turns", ev.get("num_turns"))):
            a = prev.get(k)
            res.usage[k] = v if _num(a) is None else a if _num(v) is None else a + v
        mu = ev.get("modelUsage")  # 모델별 몫(하위 에이전트 포함) — 실제로 쓴 모델이 여기 보인다(issue #195)
        if isinstance(mu, dict) and mu:
            res.usage["models"] = {m: {"input_tokens": v.get("inputTokens"), "output_tokens": v.get("outputTokens"),
                                       "cache_read_input_tokens": v.get("cacheReadInputTokens"),
                                       "cache_creation_input_tokens": v.get("cacheCreationInputTokens"),
                                       "cost_usd": v.get("costUSD")}
                                   for m, v in mu.items() if isinstance(v, dict)}
        elif prev.get("models"):
            res.usage["models"] = prev["models"]
        if res.tally and res.tally.tools:
            res.usage.update(res.tally.out())
        if d := denials(ev.get("permission_denials")):
            res.usage["permission_denials"] = d


DENIALS = 5  # usage.permission_denials에 남길 막힌 호출 수


def denials(items):
    """허용 목록(--allowedTools)에 안 맞아 "requires approval"로 막힌 호출(issue #390). 같은 명령이 한 번은 되고 한 번은
    막혔다면 대개 글자가 달랐다(`| tail`·`2>&1`·`cd … &&`가 붙음) — 실제 명령 원문을 남겨 run.ended에서 맞대 보게 한다."""
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        inp = it.get("tool_input") if isinstance(it.get("tool_input"), dict) else {}
        target = next((inp[f] for f in ("command", "file_path", "path", "url") if isinstance(inp.get(f), str)), "")
        out.append({"tool": str(it.get("tool_name") or ""), "target": target[:300]})
    return out[:DENIALS]
