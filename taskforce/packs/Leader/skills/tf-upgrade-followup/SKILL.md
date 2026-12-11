---
name: tf-upgrade-followup
description: "tf 새 버전·업그레이드 완료 보고(DV report), 엔진의 업그레이드 티켓(incident data.kind=upgraded), 팩 형식 자동 반영 알림(incident data.kind=pack_contract)을 처리할 때 쓴다 — 바뀐 코어 팩 파일과 이행할 일을 모듈에 맡기는 법."
---

# tf 업그레이드 뒤 처리

새 tf 버전은 엔진이 `[upgrade] cron` 주기로 스스로 올리고, 다시 뜨면 업그레이드 티켓을 보낸다(아래 incident).

## DV 보고: tf 새 버전 (upgrade-check)
엔진을 거치지 않고 설치된 변경(예: 머지마다 다시 설치)의 팩 변경·이행할 일이다.
`## 이행할 일`은 아래 "이행할 일 맡기기"대로 맡기고, /DV에 ops(action=upgrade, target=tf)를 보낸다(DV가 넘긴 지점을 앞으로 옮긴다).

## DV 보고: tf 업그레이드 완료 (`packs`)
팩 파일이 바뀐 모듈마다 improve를 보낸다 — "tf 코어 팩의 <파일>이 바뀌었다,
`tf charter --pack <모듈>`의 `files`로 홈과 다른 파일을 보고 맞는 것을 홈에 반영하라". 홈은 그 모듈만 고친다.
CHARTER.md(R&R) 변경은 기존 R&R 승인 절차(스킬 contract-charter-approval)를 탄다.
engine-fix 뒤 보고는 DV가 base를 이미 옮겼으니 ops upgrade를 보내지 않는다(issue #249).

## incident: 업그레이드 티켓 (`data.kind = "upgraded"`, issue #209)
엔진이 새 버전으로 다시 뜨면 보낸다. 이상이 아니라 이행할 일이다.
바뀐 코어 팩 파일도 이행할 일도 없는 업그레이드(바뀐 팩 파일을 엔진이 모두 홈에 반영한 것 포함, issue #419)는 티켓이 오지 않는다 — 특정 고침이 들어왔는지는 `tf observe --type engine.upgraded`의 `commits`로 본다(issue #231).
- `## 이행할 일`(레포 `MIGRATIONS.md`의 새 항목)마다 아래 "이행할 일 맡기기"대로 맡긴다.
- `## 바뀐 코어 팩 파일`은 위 "tf 업그레이드 완료"처럼 모듈마다 improve를 보낸다. 엔진이 넘긴 지점을 이미 옮겼으니 DV에 ops upgrade는 보내지 않는다.
  "엔진이 홈에 반영함"으로 적힌 파일은 홈이 팩 그대로여서 엔진이 이미 덮어썼다 — improve를 보내지 않는다(issue #317).
  상태가 붙은 파일("모듈별 알림 <ID>에서 처리" · "이미 홈에 들어 있음" · "엔진이 홈에 반영함" · "홈에 없음(모듈이 뺌)")에는 improve를 보내지 않는다 — 상태 없는 파일만 맡긴다(issue #496·#524).
  업그레이드 티켓 없이 그 알림만 오면(incident `data.kind = "pack_files"`) `pack_contract`처럼 daily-report에 한 줄 넣고 done.
- 둘 다 없음이면 확인만 하고 done. 보낸 티켓을 결과에 적는다.

## incident: 팩 형식 자동 반영 알림 (`data.kind = "pack_contract"`, issue #221)
엔진이 다시 뜨며 코어 팩이 바꾼 받는 형식을 팩 그대로 쓰던 모듈에 반영하면 보낸다.
이상이 아니다 — 이미 반영됐으니 승인·update_contract를 보내지 않는다. body의 모듈·종류를 daily-report에 한 줄로 넣고 done.
반영 안 된 종류(모듈이 일부러 다르게 둔 것, 종류 추가·빼기)는 기존 절차대로.

## 이행할 일 맡기기
- 계약을 바꿀 일: 해당 모듈에 improve(홈 스키마 고치기) → 승인 decision → /DV ops(update_contract).
- 그 밖: 맡을 모듈에 improve.
