"""인스턴스 자가 업그레이드(issue #120) — tf 설치본과 설치할 때 따라간 곳(보통 main)을 커밋으로 비교하고, 다시 설치한다.

엔진은 판단하지 않는다 — 올릴지는 Leader가 정한다. 여기는 기계적인 일만:
- installed(): pip가 남긴 direct_url.json에서 설치본(url·ref·commit)
- latest(): git ls-remote로 따라가는 곳의 지금 커밋
- compare(): 두 커밋 사이 커밋 목록과 바뀐 코어 팩 파일(GitHub이면 gh api로, 못 하면 error만)
- reinstall(): 이 엔진을 띄운 파이썬(sys.executable)의 venv에 다시 설치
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


def latest(url, ref):
    out = _run(["git", "ls-remote", url, ref], 60).split()
    if not out:
        raise UpgradeError(f"{url}에 {ref}가 없어요")
    return out[0]


def compare(url, base, head):
    """base..head의 커밋([{sha, title}])과 바뀐 코어 팩 파일({모듈: [파일]}). GitHub 레포가 아니거나 gh가 안 되면 error."""
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return {"commits": None, "packs": None, "error": "GitHub 레포가 아니라 바뀐 것을 비교하지 못해요"}
    try:
        d = json.loads(_run(["gh", "api", f"repos/{m[1]}/{m[2]}/compare/{base}...{head}"], 60))
    except (UpgradeError, ValueError) as ex:
        return {"commits": None, "packs": None, "error": str(ex)}
    packs = {}
    for f in d.get("files") or []:
        if f["filename"].startswith(PACKS):
            mod, _, rest = f["filename"][len(PACKS):].partition("/")
            packs.setdefault(mod, []).append(rest)
    commits = [{"sha": c["sha"][:7], "title": c["commit"]["message"].splitlines()[0]} for c in d.get("commits") or []]
    return {"commits": commits, "packs": packs}


def reinstall(url, ref):
    spec = f"git+{url}" + ("" if ref == "HEAD" else f"@{ref}")
    _run([sys.executable, "-m", "pip", "install", "-q", "--force-reinstall", "--no-deps", spec], 600)
