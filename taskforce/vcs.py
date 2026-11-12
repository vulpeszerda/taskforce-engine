"""설정 영역 자동 커밋(issue #403) — 운영 중 바뀌는 층 설정·모듈 홈 파일을 인스턴스 레포에 남긴다.

- 인스턴스 레포 = 프로젝트 폴더가 곧 git 최상위인 저장소. 아니면(레포 없음·더 바깥 레포의 안쪽·안쪽 층) 끈다.
- 설정 영역만, 경로를 지정해서 add·commit한다 — 사람이 같은 레포에서 작업 중인 다른 파일은 담지 않는다.
  실행 상태(notes/·work/·tickets.db·events.jsonl·runs/·backups/·secrets.toml 등)는 영역 밖이다.
- 홈이 .gitignore(`homes/`)에 걸려 있어도 -f로 담는다. 자기 .git이 있는 홈은 바깥 레포가 담을 수 없어 건너뛴다.
"""
import os
import subprocess

LAYER_FILES = ("config.toml", "rules.md")  # .taskforce/ 아래
HOME_ITEMS = ("CHARTER.md", "RULES.md", "GOALS.md", "MODULE.md", "module.toml", "agent.toml",
              "skills", "tools", "scripts", "schemas", "knowledge")
SKIP_DIRS = ("__pycache__", ".git")
TIMEOUT = 60


class VCSError(Exception):
    pass


def _git(project, *args, stdin=None, env=None):
    r = subprocess.run(["git", "-C", project, *args], input=stdin, capture_output=True, timeout=TIMEOUT,
                       env={**os.environ, **(env or {})})
    if r.returncode != 0:
        raise VCSError((r.stderr or r.stdout).decode("utf-8", "replace").strip()[:300] or f"git {args[0]} 실패")
    return r.stdout.decode("utf-8", "replace")


def is_repo(project):
    """프로젝트 폴더가 git 최상위이고, 사람이 rebase·merge 중이 아니면 True."""
    try:
        top = _git(project, "rev-parse", "--show-toplevel").strip()
        gd = _git(project, "rev-parse", "--absolute-git-dir").strip()
    except (VCSError, OSError, subprocess.SubprocessError):
        return False
    if os.path.realpath(top) != os.path.realpath(project):
        return False
    return not any(os.path.exists(os.path.join(gd, x))
                   for x in ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"))


def head(project):
    """HEAD 커밋 ID — 아직 커밋이 없으면 None."""
    try:
        return _git(project, "rev-parse", "--verify", "-q", "HEAD").strip() or None
    except VCSError:
        return None


def _walk(path):
    if os.path.isfile(path):
        yield path
        return
    for d, dirs, files in os.walk(path):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            if not f.endswith(".pyc") and f != "secrets.toml":
                yield os.path.join(d, f)


def _in_area(rel, roots):
    parts = rel.split("/")
    if parts[0] == ".taskforce" and len(parts) == 2 and parts[1] in LAYER_FILES:
        return True
    if parts[-1] == "secrets.toml" or parts[-1].endswith(".pyc") or any(p in SKIP_DIRS for p in parts):
        return False
    for r in roots:
        if rel.startswith(r + "/") and rel[len(r) + 1:].split("/")[0] in HOME_ITEMS:
            return True
    return False


def area(project, roots):
    """(담을 파일 목록 — 프로젝트 기준 상대 경로, 건너뛴 홈) — 지금 있는 파일과 이미 커밋된 파일(지워진 것을 잡으려고)."""
    project = os.path.realpath(project)
    rels, skipped = [], []
    for root in roots:
        rel = os.path.relpath(os.path.realpath(root), project)
        if rel.startswith("..") or rel == ".":
            continue
        if os.path.exists(os.path.join(root, ".git")):
            skipped.append(rel)
        else:
            rels.append(rel.replace(os.sep, "/"))
    # 등록이 풀린 홈의 지워진 파일도 잡도록 코어 홈 자리는 늘 본다
    tracked_roots = set(rels) | {"/".join(p.split("/")[:3]) for p in
                                 _git(project, "ls-files", "-z", "--", ".taskforce/homes").split("\0")
                                 if p.count("/") >= 3}
    tracked_roots -= set(skipped)
    files = set()
    for name in LAYER_FILES:
        if os.path.isfile(os.path.join(project, ".taskforce", name)):
            files.add(f".taskforce/{name}")
    for rel in rels:
        for item in HOME_ITEMS:
            for p in _walk(os.path.join(project, rel, item)):
                files.add(os.path.relpath(p, project).replace(os.sep, "/"))
    for p in _git(project, "ls-files", "-z", "--", ".taskforce", *rels).split("\0"):
        if p and _in_area(p, tracked_roots):
            files.add(p)
    files = {p for p in files if _in_area(p, tracked_roots)}
    return sorted(files), skipped


def commit(project, files, author, message):
    """files를 담아 커밋한다. 바뀐 것이 없으면 None, 있으면 {"commit", "files"}.
    작성자 = 바꾼 쪽(모듈 주소·@outer), 커미터 = taskforce. 사람의 git 훅·서명 설정은 타지 않는다."""
    if not files:
        return None
    spec = "\0".join(files).encode()
    _git(project, "add", "-A", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", stdin=spec)
    wanted = set(files)
    staged = [p for p in _git(project, "diff", "--cached", "--name-only", "--no-renames", "-z").split("\0") if p in wanted]
    if not staged:
        return None
    env = {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": "taskforce@localhost",
           "GIT_COMMITTER_NAME": "taskforce", "GIT_COMMITTER_EMAIL": "taskforce@localhost"}
    _git(project, "-c", "commit.gpgsign=false", "commit", "--no-verify", "-q", "-m", message,
         "--pathspec-from-file=-", "--pathspec-file-nul", stdin="\0".join(staged).encode(), env=env)
    return {"commit": _git(project, "rev-parse", "HEAD").strip(), "files": len(staged)}
