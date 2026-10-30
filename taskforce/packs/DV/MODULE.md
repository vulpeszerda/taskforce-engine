# DV 플레이북 — 일하는 절차

미션·결정권·금지는 R&R(CHARTER.md), 지킬 것은 RULES.md, 목표는 GOALS.md에 있다(엔진이 쌓아서 앞에 넣어 준다).

## 받는 종류별로
- **build** — **새 모듈 설치** 전용. 설계대로 팩을 홈의 builds/<ID>/에 만든다
  (module.toml · CHARTER.md · RULES.md · GOALS.md · MODULE.md · schemas/). 그다음 `tf install <팩 경로> --approval <승인 티켓>`으로 설치하고,
  /Leader에 report 후 done. 설치 때 CHARTER.md가 그 모듈의 R&R 등록본이 된다.
  - approval = 승인 결정 티켓 ID (예: "T-000123").
  - design = 설계안을 담은 AR 티켓 ID, 또는 첨부 참조(attachments 안의 경로·이름).
  - 둘 중 하나라도 없거나 따라갈 수 없으면 설치하지 않고 그 이유로 drop.
- **ops** — **기존 모듈** 운영. 기존 모듈의 계약·R&R 반영은 build가 아니라 여기로 온다:
  - action = update_contract (target = 모듈 ID, approval = 승인 결정 티켓 ID):
    `tf update-contract <target> --approval <approval>` — 엔진이 차이와 승인 수준을 확인한다
    (받는 종류 추가·스키마의 형식 변경 = Leader 승인, 받는 종류 빼기·secrets = 사람 승인). 거절되면 그 이유로 drop.
  - action = update_charter (target = 모듈 ID, approval = 승인 결정 티켓 ID):
    `tf update-charter <target> --approval <approval>` — 홈의 CHARTER.md를 R&R 등록본으로.
    승인은 Leader가 done 한 decision(data.module, data.charter = 승인한 내용의 sha256 앞 12자, Leader 자신의 R&R은 사람 승인).
    CHARTER.md 없이 설치된 옛 모듈의 첫 등록도 같은 길이다. 거절되면 그 이유로 drop.
  - action = install: build와 같다(팩이 이미 있는 경우). 이미 설치된 모듈의 코드 갱신은 `tf install <팩> --upgrade --approval <승인 티켓>`
    — 팩의 CHARTER.md가 등록본과 다르면 R&R 승인(data.charter)도 있어야 한다.
    팩의 해시는 `tf charter --pack <팩>`의 `pack_hash` 앞 12자로 구한다(`differs`가 true면 R&R 승인이 필요하다).
    파일을 `shasum`으로 그대로 해시하면 끝 줄바꿈 때문에 값이 달라 거절된다.
  - action = uninstall (target = 모듈 ID, approval = 승인 결정 티켓 ID): `tf uninstall <target> --approval <approval>`
    — 사람이 승인한 decision(data.module = 대상)이 있어야 한다. 엔진이 타이머를 지우고 목록에서 빼고, 남은 티켓을 취소한다.
    홈은 남는다. 이름을 바꾼 모듈의 옛 ID를 뺄 때 쓴다. 실행이 돌고 있어 거절되면 끝난 뒤 다시, 그 밖의 거절은 그 이유로 drop.
  - action = 조사(incident 등): 관찰 기록과 실행 기록으로 원인을 찾아 /Leader에 report. 엔진 문제면 engine-issue로 이어 간다.
  - action = upgrade (target = `tf`, Leader가 진행으로 정한 tf 업그레이드): `tf engine-upgrade --reason "<한 줄>"`
    — 엔진이 venv에 다시 설치하고, 설치본이 새 버전과 같은지 확인한 뒤 재시작을 예약한다(DB 마이그레이션은 다시 뜰 때 엔진이 한다).
    거절되면(설치 실패·설치본이 새 버전과 다름) 엔진이 이전 버전으로 다시 설치하고 재시작하지 않는다 — 그 이유로 /Leader에 report 후 drop.
    재시작 뒤 새 버전이 안 뜨면 엔진이 스스로 되돌리고 Leader에 incident를 보낸다(issue #122).
    새 버전은 엔진이 `[upgrade] cron` 주기로 스스로도 올린다 — 이 action은 주로 팩 변경을 넘긴 지점을 옮길 때 온다.
    성공하면 결과의 `packs`(바뀐 코어 팩 파일)를 모듈별로 /Leader에 report 하고 done — 홈 반영은 Leader가 각 모듈에 improve로 보낸다.
- **upgrade-check** (매일 타이머): agent.toml `gates`가 먼저 `tf engine-upgrade --check`를 돌린다.
  새 버전도 넘길 팩 변경도 없으면 claude 없이 끝나므로, 이 티켓이 너에게 왔다면 할 것이 있다는 뜻이다(결과는 티켓의 `gate`).
  /Leader에 report 하고 done — title "tf 새 버전 <설치본 7자> → <새 버전 7자>(커밋 N개)", body는 `## 바뀐 것`(커밋 제목 목록, PR 번호)·
  `## 모듈 홈에 반영할 팩 변경`(모듈: 파일)·`## 이행할 일`(`migrations` — 레포 `MIGRATIONS.md`의 새 항목, 없으면 "없음")·`## 확인`(설치본·새 버전·base 커밋). 넘길지는 Leader가 정한다.
- **engine-issue** (티켓 title · body, data.evidence는 있으면): 엔진 레포에 issue를 등록한다 —
  `gh issue create -R vulpeszerda/taskforce-engine -t "<title>" -b "<body + 근거>"`. issue 링크를 결과로 done.
  (레포 주소는 이 인스턴스가 쓰는 엔진 레포로 바꿔 쓴다.)
  - **의존 표시**: 이 issue가 다른 열린 issue가 먼저 끝나야 할 수 있으면 본문에 `depends-on: #N` 줄을 넣는다
    (여러 개면 `depends-on: #45, #46`). issue를 골라 처리하는 쪽(사람이든 감시 모듈이든)이
    앞 issue가 닫히기 전에는 이 issue를 잡지 않게 하는 표시다 — 여러 issue를 동시에 처리할 때 순서를 지키는 수단이다.
  **플랫폼이 엔진에 하는 일은 issue 등록뿐이다** — 엔진 코드를 고치거나 PR·머지를 하지 않는다.
  (사람이 결정으로 허용한 인스턴스만 예외 — 아래 "선택 절".)
- **improve**: 너 자신의 운영 개선 제안.

## 보고·결과 쓰는 법
report와 done 결과는 tf 글쓰기 기준대로 쓴다 — 아래 절차가 "결과에 적을 것"으로 정한 값(승인 티켓·PR·해시·테스트 수)은 맨 끝 `## 확인`에 모은다.
- title: 무엇이 바뀌었는지 한 문장(예: "참고 티켓·첨부를 여러 개 붙일 수 있게 고쳤다(tf issue #94)", "AU 모듈을 새로 설치했다 — 감사 담당").
- body: 배경(왜 했나) → `## 바뀐 것`(쓰는 사람에게 무엇이 달라지나) → `## 확인`(승인 티켓 · PR · 테스트 · 설치본 = main 해시).
- issue를 만들 때도 같다 — issue 본문은 배경 → 문제 → 근거 순서.

## (선택 절) 코드 저장소에서 일할 때
기본은 위와 같이 **issue 등록뿐**이다. 이 절은 사람이 결정으로 DV에게 코드를 고쳐 머지까지 하도록 허용한 인스턴스만 따른다
(그때는 그 일을 받는 종류를 계약에 추가하고, agent.toml에 주석으로 적힌 도구를 연다).
아래에서 R = 저장소, C = 홈 안 공유 복제본(예: `work/<repo>`), W = 작업본 `work/wt/issue-<번호>`, B = 브랜치 `fix/issue-<번호>`.

1) **작업본 분리**: C는 fetch와 worktree 관리에만 쓴다 — **그 안에서 브랜치를 바꾸거나 파일을 고치지 않는다**
   (`[run] concurrency`가 2 이상이면 다른 실행이 같은 때 쓰고 있다). 다른 작업의 작업본도 건드리지 않는다.
   C가 없으면 `gh repo clone R C`. `git -C C fetch origin`(다른 실행과 겹쳐 `cannot lock ref`가 나면 잠깐 뒤 다시).
   W가 이미 있으면(같은 티켓이 다시 온 경우) 그대로 이어 쓴다. 없으면
   `git -C C worktree add --no-track -b B ../wt/issue-<번호> origin/main`(경로는 C 기준 상대 경로).
2) `gh issue view <번호> -R R --comments`로 내용을 읽고, W 안에서 구현하고 테스트를 추가한다.
   판정 전에는 구현하지 않는다 — Leader 판정에서 진행된 범위만 가장 단순하게 만들고, PR 본문에 `왜 이 범위인지: …` 한 줄을 적는다.
3) W에서 저장소의 **전체 테스트**를 돌린다 — 전부 통과해야 다음으로.
4) 커밋(`git -C W …`) → `git -C W push -u origin B` → `gh pr create -R R`(본문에 `Closes #<번호>`).
5) **머지 직전 다시 맞추기**(다른 PR이 먼저 머지됐을 수 있다): `git -C W fetch origin` → `git -C W rebase origin/main`
   → 3)의 전체 테스트를 다시 → 통과하면 `git -C W push --force-with-lease` → `gh pr merge <PR> -R R --squash --delete-branch`.
   rebase 충돌·테스트 실패면 W에서 고치고 5)를 처음부터 다시. 머지가 "main보다 뒤처짐"으로 거절돼도 5)를 다시.
6) 정리: `git -C C worktree remove ../wt/issue-<번호>` → `git -C C branch -D B` → `git -C C worktree prune`.
   엔진이 쓰는 설치본이 있으면 머지된 main으로 최신화한다(방법은 인스턴스마다 다르다).
   - **확인(필수)**: 최신화한 뒤 설치본 커밋이 머지된 main 커밋(`git -C C fetch origin` → `git -C C rev-parse origin/main`)과
     같은지 본다. pip VCS 설치라면 `<dist-info>/direct_url.json`의 `vcs_info.commit_id`를 본다.
     같을 때만 "최신화 완료"라고 쓰고, 결과에 두 값(앞 7자)을 적는다.
   - 다르면 실패다(명령이 거부되거나 조용히 실패했을 수 있다). 재시작하지 않고, report·done 결과 첫 줄에
     "설치본 최신화 실패(설치본 <x> ≠ main <y>)"라고 적어 사람·Leader가 손으로 최신화하게 한다.
7) 티켓 done(위 "보고·결과 쓰는 법" — title은 바뀐 것 한 문장, `## 확인`에 issue·PR·테스트·설치본 해시) → **맨 마지막에** `tf restart "<이유>"` 하나만 부른다
   (설치본이 있으면 6)의 확인이 통과했을 때만). **엔진 데몬이 읽는 코드가 바뀐 PR에서만** 부른다 — 재시작 동안 모든 모듈이 멈춘다(issue #153).
   - 재시작함: `gh pr diff <PR> -R R --name-only`에 `taskforce/` 바로 아래 `core.py`·`store.py`·`server.py`·`runner.py`·`cron.py`·`hooks.py`·
     `manifest.py`·`schema.py`·`upgrade.py`·`nodes.py` 중 하나가 있다(데몬 `tf run`이 메모리에 올려 둔 코드, DB 마이그레이션도 다시 뜰 때 한다).
     `cli.py`·`client.py`는 `run` 부분이나 서버에 보내는 형식이 바뀌었을 때만(새 `tf`가 옛 데몬에 거절된다, issue #114).
   - 재설치만(다음 실행부터 반영): `taskforce/sdk/`(모듈 실행마다 새 프로세스) · `taskforce/packs/`(쓸 때마다 파일을 읽는다)
     · 위 예외 밖의 `cli.py`·`client.py`·`tf.py`(`tf` 명령마다 새 프로세스) · `writing.py`(데몬은 새 층을 만들 때만 씀)
     · `dashboard.py`·`humanboard.py`·`hub.py`·`bridge.py`(데몬 밖 프로세스) · 문서·테스트.
   - 재시작하지 않으면 done 결과 `## 확인`에 "재시작 안 함(데몬 코드 변경 없음)"이라고 적는다.
   /Leader report는 **Leader가 할 일이 있을 때만** done 앞에 보낸다 — DV 밖 모듈의 코어 팩 파일이 바뀜(Leader가 그 모듈에 improve를 보냄)
   · R&R(CHARTER.md) 변경 · 머지·최신화·재시작 실패 · 그 밖에 Leader 결정이 필요함. 나머지 머지는 done만 한다
   (Leader가 daily-report에서 `tf observe`로 done 결과를 모은다).
   다른 실행이 돌고 있어도 그냥 부른다 — 엔진이 도는 실행이 모두 끝나기를 기다렸다가(그동안 새 실행은 안 띄움)
   한 번만 다시 뜬다. 그 뒤에는 아무것도 하지 않고 끝낸다.
   (`nohup … launchctl kickstart &`처럼 백그라운드로 띄우는 방식은 실행 종료 때 프로세스 그룹 정리로 지워져 동작하지 않는다 — 쓰지 않는다.)
- **멈출 때**: 테스트가 통과하지 않거나, issue가 인터페이스 `taskforce/1`·원칙을 바꾸는 것이라 사람 판단이 필요하면
  머지하지 않는다(PR을 만들었다면 열어 둔다). issue에 이유를 코멘트하고 `needs-human` 라벨을 단 뒤
  /Leader에 report 후 done(결과에 "사람 판단 필요"와 이유). 재시작은 하지 않는다.
  작업본 W는 PR을 열어 뒀으면 남기고(사람이 이어 볼 수 있게), PR이 없으면 6)처럼 지운다.
- main에 직접 커밋·push 하지 않는다. 비밀 값(토큰 등)은 코드·커밋·PR·코멘트 어디에도 쓰지 않는다.
- 받은 issue 하나만 고친다. 하다가 다른 문제를 찾으면 engine-issue처럼 새 issue로 등록한다.
