"""인스턴스 자가 업그레이드(issue #120) — tf 설치본과 설치할 때 따라간 곳(보통 main)을 커밋으로 비교하고, 다시 설치한다.

새 버전은 엔진이 [upgrade] cron 주기로 스스로 올리고, 안 되면 되돌린다(issue #122 — core.Engine.upgrade·upgrade_switch).
여기는 기계적인 일만:
- installed(): pip가 남긴 direct_url.json에서 설치본(url·ref·commit)
- latest(): git ls-remote로 따라가는 곳의 지금 커밋
- compare(): 두 커밋 사이 커밋 목록·바뀐 코어 팩 파일·MIGRATIONS.md 새 항목(GitHub이면 gh api로, 못 하면 error만)
- reinstall(): 이 엔진을 띄운 파이썬(sys.executable)의 venv에 다시 설치
- verify(): 새 설치본으로 엔진을 열고 board를 읽어 보기(별도 프로세스)
"""
import json
import re
import subprocess
import sys
from importlib import metadata

PACKS = "taskforce/packs/"


class UpgradeError(Exception):
    pass


def installed():
    """{"url","ref","commit"} — git에서 pip로 설치한 것이 아니면(소스 실행·편집 설치) None."""
    try:
        raw = metadata.distribution("taskforce").read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None
    d = json.loads(raw) if raw else {}
    vcs = d.get("vcs_info") or {}
    if vcs.get("vcs") != "git" or not vcs.get("commit_id"):
        return None
    return {"url": d["url"], "ref": vcs.get("requested_revision") or "HEAD", "commit": vcs["commit_id"]}


def _run(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise UpgradeError(f"{cmd[0]} 실행 실패: {ex}")
    if r.returncode:
        raise UpgradeError(f"{' '.join(cmd[:3])} 실패(종료 코드 {r.returncode}): {(r.stderr or r.stdout).strip()[-500:]}")
    return r.stdout


def is_commit(ref):
    """커밋 SHA(40자)인가 — 커밋으로 설치하면 requested_revision이 SHA라 따라갈 곳으로 못 쓴다(issue #162)."""
    return bool(re.fullmatch(r"[0-9a-f]{40}", ref or ""))


def latest(url, ref):
    out = _run(["git", "ls-remote", url, ref], 60).split()
    if not out:
        raise UpgradeError(f"{url}에 {ref}가 없어요")
    return out[0]


def compare(url, base, head):
    """base..head의 커밋([{sha, title}])과 바뀐 코어 팩 파일({모듈: [파일]}). GitHub 레포가 아니거나 gh가 안 되면 error."""
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return {"commits": None, "packs": None, "migrations": None, "error": "GitHub 레포가 아니라 바뀐 것을 비교하지 못해요"}
    try:
        d = json.loads(_run(["gh", "api", f"repos/{m[1]}/{m[2]}/compare/{base}...{head}"], 60))
    except (UpgradeError, ValueError) as ex:
        return {"commits": None, "packs": None, "migrations": None, "error": str(ex)}
    packs = {}
    for f in d.get("files") or []:
        if f["filename"].startswith(PACKS):
            mod, _, rest = f["filename"][len(PACKS):].partition("/")
            packs.setdefault(mod, []).append(rest)
    commits = [{"sha": c["sha"][:7], "title": c["commit"]["message"].splitlines()[0]} for c in d.get("commits") or []]
    return {"commits": commits, "packs": packs, "migrations": migrations(d.get("files") or [])}


MIGRATIONS = "MIGRATIONS.md"


def migrations(files):
    """MIGRATIONS.md에 base..head 사이 새로 생긴 항목(`- ` 줄) — 인스턴스가 이행할 일(issue #209). 두 버전의 차이(patch)의 더한 줄만 본다."""
    f = next((f for f in files if f["filename"] == MIGRATIONS), None)
    return [ln[3:].strip() for ln in (f or {}).get("patch", "").splitlines() if ln.startswith("+- ")]


def reinstall(url, ref):
    """ref = 브랜치·태그·커밋. 올릴 때는 확인한 새 커밋, 되돌릴 때는 이전 설치본의 커밋을 준다(issue #122·#162)."""
    spec = f"git+{url}" + ("" if ref == "HEAD" else f"@{ref}")
    _run([sys.executable, "-m", "pip", "install", "-q", "--force-reinstall", "--no-deps", spec], 600)


def verify(project):
    """새로 설치된 tf를 별도 프로세스로 띄워 엔진을 열고(DB 마이그레이션 포함) board를 읽어 본다(issue #122).
    -I: 작업 디렉터리·PYTHONPATH의 소스가 아니라 설치본을 시험한다. 성공이면 None, 아니면 이유."""
    code = "import sys; from taskforce.cli import engine_main; sys.exit(engine_main(sys.argv[1:]))"
    try:
        _run([sys.executable, "-I", "-c", code, "human", project, "board"], 300)
    except UpgradeError as ex:
        return str(ex)
    return None
