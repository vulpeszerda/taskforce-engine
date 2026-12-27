---
name: engine-fix
description: "(선택 절) 사람이 결정으로 DV에게 코드 수정·머지를 허용한 인스턴스에서 issue 하나를 고쳐 머지할 때 쓴다 — 작업본 분리, 테스트, PR, 머지 전 검수, 머지 직전 rebase, 설치본 최신화·확인, 재시작 판단, 멈출 때."
---

# (선택 절) 코드 저장소에서 일할 때

기본은 **issue 등록뿐**이다. 이 절은 사람이 결정으로 DV에게 코드를 고쳐 머지까지 하도록 허용한 인스턴스만 따른다
(그때는 그 일을 받는 종류를 계약에 추가하고, agent.toml에 주석으로 적힌 도구를 연다 — 그 도구로 도는 줄은 `<!-- cmd-ok -->`로 표시해 둔다).
아래에서 R = 저장소, C = 홈 안 공유 복제본(예: `work/<repo>`), W = 작업본 `work/wt/issue-<번호>`, B = 브랜치 `fix/issue-<번호>`.

## 절차
1) **작업본 분리**: C는 fetch와 worktree 관리에만 쓴다 — **그 안에서 브랜치를 바꾸거나 파일을 고치지 않는다**
   (`[run] concurrency`가 2 이상이면 다른 실행이 같은 때 쓰고 있다). 다른 작업의 작업본도 건드리지 않는다.
   C가 없으면 `gh repo clone R C`. `git -C C fetch origin`(다른 실행과 겹쳐 `cannot lock ref`가 나면 잠깐 뒤 다시). <!-- cmd-ok -->
   W가 이미 있으면(같은 티켓이 다시 온 경우) 그대로 이어 쓴다. 없으면
   `git -C C worktree add --no-track -b B ../wt/issue-<번호> origin/main`(경로는 C 기준 상대 경로). <!-- cmd-ok -->
2) `gh issue view <번호> -R R --json title,body,comments`로 내용을 읽고, W 안에서 구현하고 테스트를 추가한다.
   판정 전에는 구현하지 않는다 — Leader 판정에서 진행된 범위만 가장 단순하게 만들고, PR 본문에 `왜 이 범위인지: …` 한 줄을 적는다.
   **팩 글에 명령 예시를 새로 쓰면** 그 줄을 인스턴스 홈의 같은 글(`.taskforce/homes/<모듈>/`)과 맞대 옵션을 맞춘다 —
   홈에서 쓰던 방식을 팩에 옮기다 옵션(예: `--limit`)이 빠지면 그것만 고치는 issue가 따로 한 사슬을 돈다. 내가 쓴 줄을 맞추는 것이므로 범위 안이다.
   **읽기는 좁게** — 한 번 읽은 글은 남은 모든 턴에서 다시 읽혀 비용이 된다:
   - 1만 자 넘는 엔진 파일(`taskforce/core.py`·`cli.py`·`runner.py`·`dashboard.py`·`docs/INTERFACE.md` 등)은 통째로 Read 하지 않는다.
     Grep(`-n`)으로 고칠 줄을 찾고, Read `offset`/`limit`로 그 주변(보통 80줄 이내)만 본다.
   - 한 번 본 범위는 다시 읽지 않는다. 고친 뒤 확인은 Edit 성공과 테스트로 한다.
   - Bash `sed -n`·`cat`·`git show`로 큰 범위를 찍지 않는다. diff는 `git -C W diff --stat` 먼저, 필요한 파일만 본다. <!-- cmd-ok -->
   - 테스트 출력은 통과면 끝 몇 줄만, 실패면 `FAIL:`/`ERROR:`와 그 traceback만 본다.
3) W에서 저장소의 **전체 테스트**를 돌린다 — 전부 통과해야 다음으로.
3.5) **새 테스트가 수정 없이는 실패하나**(issue #492 — 수정 전 코드에서도 통과하는 테스트는 버그를 못 잡는다):
   - 이번 PR이 바꾼 **코드 파일**(테스트가 아닌 `.py` — `tests/` 밖이고 이름이 `test_`로 시작하지 않음)만 base(머지 직전 main)로
     되돌린 임시 작업본을 만든다(예: `git -C C worktree add --detach W-red HEAD` 뒤 그 파일들을 `git -C W-red checkout origin/main -- <파일>`). <!-- cmd-ok -->
     PR이 새로 만든 코드 파일은 지운다.
   - 그 상태에서 PR이 넣거나 바꾼 `tests/test_*.py` 모듈만 돌린다. 끝나면 임시 작업본을 지운다.
   - 하나 이상 실패하면 통과 — 실패한 테스트 이름을 결과 `## 확인`에 적는다.
   - 코드 `.py` 변경이 없으면(문서만·팩 글만·테스트만 고친 PR) 건너뛴다.
   - 다 통과하거나, 코드는 바꿨는데 바꾼 테스트 파일이 없거나, 실패가 모두 테스트 모듈 import·수집 오류뿐이면
     (새 이름을 모듈 맨 위에서 import하면 옛 코드의 동작은 돌아 보지 못한 것이다) 머지하지 않는다. 수정이 없으면 실패하는 테스트로 보강한다
     (import 오류뿐이면 옛 코드에도 있는 이름만으로 동작을 보는 테스트를 더한다).
     보강할 수 없으면(리팩터처럼 동작이 같거나, 테스트로 재현할 수 없는 환경 문제) PR 본문에 `no-red-test: <이유>` 한 줄을 쓴다.
     썼으면 done 결과 `## 확인`에도 같은 줄을 적는다 — AU 정기 감사가 티켓 기록에서 센다(tf issue #494).
4) 커밋(`git -C W …`) → `git -C W push -u origin B` → `gh pr create -R R`(본문에 `Closes #<번호>`). <!-- cmd-ok -->
4.5) **머지 전 검수**(issue #542): `tf dir`에 /RV가 있으면 이 단계 대신 MODULE.md의 검수 절대로 RV에 맡기고(한 PR을 두 번 검수하지 않는다),
   불합격을 고쳤으면 3)과 3.5)부터 다시 돌린 뒤 맡긴다. 합격이면 5)로 간다. RV가 없으면 구현한 대화를 이어받지 않는 새 `Agent` 서브에이전트(`fork` 말고, `run_in_background: false`)에 맡긴다.
   - 넘기는 것은 issue 제목·본문·코멘트(2)의 명령)와 PR diff(`gh pr diff <PR> -R R`)뿐이다. 내 설명·PR 본문은 넘기지 않는다. <!-- cmd-ok -->
     파일은 고치지 말고, 꼭 고쳐야 할 것(must-fix)과 그 근거만 답하게 한다.
   - must-fix가 있으면 고치고 3)과 3.5)를 처음부터 다시 돌린다(검수는 테스트를 대신하지 않는다) → 커밋·push → 새 서브에이전트에게 한 번 더 검수받는다.
     두 번째에도 남으면 머지하지 않고 "멈출 때"를 따른다.
   - 검수 결과(횟수, must-fix와 처리)를 done 결과 `## 확인`에 한 줄 적는다.
5) **머지 직전 다시 맞추기**(다른 PR이 먼저 머지됐을 수 있다): `git -C W fetch origin` → `git -C W rebase origin/main` <!-- cmd-ok -->
   → 3)의 전체 테스트와 3.5)를 다시 → 통과하면 `git -C W push --force-with-lease` → `gh pr merge <PR> -R R --squash --delete-branch`. <!-- cmd-ok -->
   rebase 충돌·테스트 실패면 W에서 고치고 5)를 처음부터 다시. 머지가 "main보다 뒤처짐"으로 거절돼도 5)를 다시.
6) 정리: `git -C C worktree remove ../wt/issue-<번호>` → `git -C C branch -D B` → `git -C C worktree prune`. <!-- cmd-ok -->
   엔진이 쓰는 설치본이 있으면 머지된 main으로 최신화한다(방법은 인스턴스마다 다르다).
   - **확인(필수)**: 최신화한 뒤 설치본 커밋이 머지된 main 커밋(`git -C C fetch origin` → `git -C C rev-parse origin/main`)과 <!-- cmd-ok -->
     같은지 본다. pip VCS 설치라면 `<dist-info>/direct_url.json`의 `vcs_info.commit_id`를 본다.
     같을 때만 "최신화 완료"라고 쓰고, 결과에 두 값(앞 7자)을 적는다.
   - 다르면 실패다(명령이 거부되거나 조용히 실패했을 수 있다). 재시작하지 않고, report·done 결과 첫 줄에
     "설치본 최신화 실패(설치본 <x> ≠ main <y>)"라고 적어 사람·Leader가 손으로 최신화하게 한다.
6.5) **넘긴 지점(base) 옮기기**(issue #249): 6)의 확인이 통과한 뒤, 다른 engine-fix가 진행 중이 아니면
   (예: 저장소에 `in-progress` 라벨이 붙은 열린 issue가 없으면) `tf engine-upgrade --reason "engine-fix #<번호> 뒤 base 옮김"`.
   설치본이 이미 main과 같으면 엔진은 다시 설치·재시작 없이 base만 옮긴다. 그래야 다음 upgrade-check가 같은 팩 변경을 다시 알리지 않고,
   Leader도 ops upgrade를 따로 보내지 않는다. 결과 `packs`(옛 base부터 main까지 바뀐 코어 팩 파일)에 DV 밖 모듈이 있으면
   7)의 /Leader report에 모듈별로 쓴다 — PR diff가 아니라 이 목록을 쓴다(그 구간에 다른 머지가 있을 수 있다). 거절되면 이유를 report에.
   진행 중이면 부르지 않는다(같은 설치본을 동시에 다시 깔지 않게) — 마지막에 끝나는 engine-fix나 upgrade-check가 잡는다.
7) 티켓 done(title은 바뀐 것 한 문장, `## 확인`에 issue·PR·테스트·설치본 해시) → **맨 마지막에** `tf restart "<이유>"` 하나만 부른다
   (설치본이 있으면 6)의 확인이 통과했을 때만). **엔진 데몬이 읽는 코드가 바뀐 PR에서만** 부른다 — 재시작 동안 모든 모듈이 멈춘다(issue #153).
   - 재시작함: `gh pr diff <PR> -R R --name-only`에 `taskforce/` 바로 아래 `core.py`·`store.py`·`server.py`·`runner.py`·`cron.py`·`hooks.py`· <!-- cmd-ok -->
     `manifest.py`·`schema.py`·`upgrade.py`·`nodes.py` 중 하나가 있다(데몬 `tf run`이 메모리에 올려 둔 코드, DB 마이그레이션도 다시 뜰 때 한다).
     `cli.py`·`client.py`는 `run` 부분이나 서버에 보내는 형식이 바뀌었을 때만(새 `tf`가 옛 데몬에 거절된다, issue #114).
   - 재설치만(다음 실행부터 반영): `taskforce/sdk/`(모듈 실행마다 새 프로세스) · `taskforce/packs/`(쓸 때마다 파일을 읽는다)
     · 위 예외 밖의 `cli.py`·`client.py`·`tf.py`(`tf` 명령마다 새 프로세스) · `writing.py`(데몬은 새 층을 만들 때만 씀)
     · `dashboard.py`·`humanboard.py`·`hub.py`·`bridge.py`(데몬 밖 프로세스) · 문서·테스트.
   - 재시작하지 않으면 done 결과 `## 확인`에 "재시작 안 함(데몬 코드 변경 없음)"이라고 적는다.
   /Leader report는 done 앞에 보낸다. Leader 결정이 꼭 필요한 것 — R&R(CHARTER.md) 변경 · 머지·최신화·재시작 실패
   · 그 밖에 Leader 결정이 필요함 — 은 보통 report로, DV 밖 모듈의 코어 팩 파일이 바뀐 것처럼 Leader가 할 일이 없을 수도 있는 것은
   `tf send /Leader report --fyi …`로 보낸다(Leader를 따로 깨우지 않고 다음 실행에 함께 간다, issue #258). 나머지 머지는 done만 한다
   (Leader가 daily-report에서 `tf observe`로 done 결과를 모은다).
   다른 실행이 돌고 있어도 그냥 부른다 — 엔진이 도는 실행이 모두 끝나기를 기다렸다가(그동안 새 실행은 안 띄움)
   한 번만 다시 뜬다. 그 뒤에는 아무것도 하지 않고 끝낸다.
   (`nohup … launchctl kickstart &`처럼 백그라운드로 띄우는 방식은 실행 종료 때 프로세스 그룹 정리로 지워져 동작하지 않는다 — 쓰지 않는다.)

## 멈출 때
테스트가 통과하지 않거나, 두 번째 검수에도 must-fix가 남거나 RV가 두 번째로 불합격시켰거나(4.5)), issue가 인터페이스 `taskforce/1`·원칙을 바꾸는 것이라 사람 판단이 필요하면
머지하지 않는다(PR을 만들었다면 열어 둔다). issue에 이유를 코멘트하고 `needs-human` 라벨을 단 뒤
/Leader에 report 후 done(결과에 "사람 판단 필요"와 이유). 재시작은 하지 않는다.
작업본 W는 PR을 열어 뒀으면 남기고(사람이 이어 볼 수 있게), PR이 없으면 6)처럼 지운다.

## 늘 지킬 것
- main에 직접 커밋·push 하지 않는다. 비밀 값(토큰 등)은 코드·커밋·PR·코멘트 어디에도 쓰지 않는다.
- 받은 issue 하나만 고친다. 하다가 다른 문제를 찾으면 engine-issue처럼 새 issue로 등록한다.
