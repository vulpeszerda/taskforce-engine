"""⑤ 레지스트리의 입력 — module.toml 읽기·검증 (INTERFACE 2절)."""
import json
import os
import re
import tomllib

from . import cron

INTERFACE = "taskforce/1"
_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_DUR = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|d)$")
_PREFIX = re.compile(r"^[A-Z0-9]{2,8}$")


class ManifestError(ValueError):
    pass


def parse_duration(text):
    m = _DUR.match(str(text).strip())
    if not m:
        raise ManifestError(f"기간 형식이 아니에요: {text!r} (예: 30s, 5m, 2h, 1d)")
    n, unit = float(m.group(1)), m.group(2)
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def default_prefix(mid):
    """티켓 번호 접두어 기본값(issue #36) — 모듈 ID를 대문자로(영문·숫자만 남긴다)."""
    return re.sub(r"[^A-Z0-9]", "", mid.upper()) or "T"


def load(path):
    """module.toml을 읽어 검증된 dict로 돌려준다. 스키마 파일은 읽어서 함께 담는다."""
    with open(path, "rb") as f:
        try:
            raw = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ManifestError(f"TOML을 읽지 못했어요: {e}") from e
    root = os.path.dirname(os.path.abspath(path))
    if raw.get("interface") != INTERFACE:
        raise ManifestError(f"interface는 {INTERFACE!r}여야 해요 (지금 {raw.get('interface')!r})")
    mid = raw.get("id", "")
    if not _ID.match(mid):
        raise ManifestError(f"id가 올바르지 않아요: {mid!r}")
    prefix = raw.get("prefix")  # 티켓 번호 접두어 — 계약이 아니라 내부 항목. 없으면 모듈 ID 대문자
    if prefix is None:
        prefix = default_prefix(mid)
    elif not (isinstance(prefix, str) and _PREFIX.match(prefix)):
        raise ManifestError(f"prefix는 영문 대문자·숫자 2~8자여야 해요: {prefix!r}")
    run = raw.get("run") or {}
    command = run.get("command")
    if not (isinstance(command, list) and command and all(isinstance(c, str) for c in command)):
        raise ManifestError("run.command는 문자열 목록이어야 해요")
    mode = run.get("mode", "oneshot")
    if mode not in ("oneshot", "daemon"):
        raise ManifestError("run.mode는 oneshot 또는 daemon이에요")
    timeout = parse_duration(run["timeout"]) if run.get("timeout") else None
    secrets = run.get("secrets", [])
    # 동시 실행 수(INTERFACE 7절, issue #52) — 기본 1. daemon은 한 실행이 늘 떠 있는 방식이라 1만 된다
    concurrency = run.get("concurrency", 1)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise ManifestError(f"run.concurrency는 1 이상의 정수여야 해요: {concurrency!r}")
    if mode == "daemon" and concurrency != 1:
        raise ManifestError("daemon 모드는 동시 실행이 1개만 돼요(run.concurrency = 1) — 안에서 나눠 처리해 주세요")
    accepts = {}
    for a in raw.get("accepts", []):
        kind = a.get("kind")
        if not kind or not isinstance(kind, str):
            raise ManifestError("accepts마다 kind가 있어야 해요")
        schema = None
        if a.get("schema"):
            sp = os.path.join(root, a["schema"])
            try:
                with open(sp, encoding="utf-8") as sf:
                    schema = json.load(sf)
            except (OSError, json.JSONDecodeError) as e:
                raise ManifestError(f"{kind}의 스키마를 읽지 못했어요: {e}") from e
        accepts[kind] = schema
    if "improve" not in accepts:
        # 코어 모듈 규약(MODULES 0-2): 모든 모듈은 improve를 받는다 — 선언이 없으면 빈 스키마로 받는다.
        accepts["improve"] = None
    timers = []
    for t in raw.get("timers", []):
        if not t.get("name"):
            raise ManifestError("timers마다 name이 있어야 해요")
        if ("every" in t) == ("cron" in t):
            raise ManifestError(f"timer {t['name']!r}에는 every와 cron 중 하나만 써 주세요")
        if "cron" in t:
            try:
                cron.parse(t["cron"])
            except cron.CronError as e:
                raise ManifestError(f"timer {t['name']!r}: {e}") from e
            timers.append({"name": t["name"], "cron": str(t["cron"]).strip()})
        else:
            timers.append({"name": t["name"], "every": parse_duration(t["every"])})
        accepts.setdefault(t["name"], None)  # @timer 티켓의 종류 = 구독 이름
    return {
        "interface": INTERFACE, "id": mid, "version": str(raw.get("version", "0")),
        "summary": raw.get("summary", ""), "root": root, "prefix": prefix,
        "run": {"command": command, "mode": mode, "timeout": timeout, "secrets": secrets,
                "concurrency": concurrency},
        "accepts": accepts, "timers": timers,
    }
