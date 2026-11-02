---
name: tf-upgrade
description: "upgrade-check 타이머 티켓이나 ops action=upgrade(target=tf) 티켓을 처리할 때 쓴다 — tf engine-upgrade 실행·실패 처리, Leader report 양식."
---

# tf 업그레이드

## upgrade-check (매일 타이머)
agent.toml `gates`가 먼저 `tf engine-upgrade --check`를 돌린다. 새 버전도 넘길 팩 변경도 없으면 claude 없이 끝나므로,
이 티켓이 왔다면 할 것이 있다(결과는 티켓의 `gate`). /Leader에 report 하고 done — 넘길지는 Leader가 정한다.
- title: "tf 새 버전 <설치본 7자> → <새 버전 7자>(커밋 N개)"
- body: `## 바뀐 것`(커밋 제목 목록, PR 번호) · `## 모듈 홈에 반영할 팩 변경`(모듈: 파일)
  · `## 이행할 일`(`migrations` — 레포 `MIGRATIONS.md`의 새 항목, 없으면 "없음") · `## 확인`(설치본·새 버전·base 커밋)

## ops action=upgrade (target = `tf`, Leader가 진행으로 정한 tf 업그레이드)
새 버전은 엔진이 `[upgrade] cron` 주기로 스스로도 올린다 — 이 action은 주로 팩 변경을 넘긴 지점을 옮길 때 온다.
1. `tf engine-upgrade --reason "<한 줄>"` — 엔진이 venv에 다시 설치하고, 설치본이 새 버전과 같은지 확인한 뒤 재시작을 예약한다
   (DB 마이그레이션은 다시 뜰 때 엔진이 한다).
2. 거절되면(설치 실패·설치본이 새 버전과 다름) 엔진이 이전 버전으로 다시 설치하고 재시작하지 않는다 — 그 이유로 /Leader에 report 후 drop.
   재시작 뒤 새 버전이 안 뜨면 엔진이 스스로 되돌리고 Leader에 incident를 보낸다(issue #122).
3. 성공하면 결과의 `packs`(바뀐 코어 팩 파일)를 모듈별로 /Leader에 `report --fyi`(알림, issue #258) 하고 done — 홈 반영은 Leader가 각 모듈에 improve로 보낸다.
