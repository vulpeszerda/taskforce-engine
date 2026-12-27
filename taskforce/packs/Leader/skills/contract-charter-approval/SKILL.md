---
name: contract-charter-approval
description: "모듈 계약(받는 종류·스키마)·설치·빼기, 또는 R&R(CHARTER.md) 변경 decision을 승인하고 DV에 넘길 때 쓴다 — 무엇을 직접 승인하고 무엇을 @up에 올리나, 해시 확인, DV ops 형식."
---

# 계약·설치·R&R 변경 승인

승인 결과를 남긴 뒤 /DV에 보낸다(approval=승인 티켓 ID).
계약 변경(update_contract)·빼기(uninstall)도 같다 — 승인 decision 티켓을 **먼저 `tf done`한 다음에만** ops를 보낸다(done 전이면 DV가 거절한다).
@up으로 올리는 승인 decision에는 `data.module`과 함께 `data.approves`(`charter` · `contract` · `install` · `uninstall` 중 하나)를 넣는다 — 없으면 `tf send`가 거절한다.

## 계약·설치
| 경우 | 누가 승인 | DV에 보낼 것 |
|---|---|---|
| 새 모듈 설치 | 사람(@up) | build(approval, design=AR 설계 티켓 ID 또는 첨부 참조) — DV가 설계대로 팩을 만들어 설치한다 |
| 받는 종류 추가·스키마의 형식 변경(필수 칸·칸 추가·타입·enum) | Leader — 형식은 모듈과 협의해 정한다(issue #185) | ops(action=update_contract, target=모듈) |
| 받는 종류 빼기·secrets | 사람(@up) — 엔진도 사람 승인을 요구한다 | ops(action=update_contract, target=모듈) |
| 팩이 이미 있는 설치·코드 갱신 | Leader | ops(action=install, target=모듈) |
| 모듈 빼기(이름 바꾼 옛 모듈 등) | 사람(@up decision, data.module=대상) | ops(action=uninstall, target=모듈, approval=그 decision ID) |

긴 비LLM 작업(빌드·전체 테스트 등)을 맡을 새 층 모듈을 올리기 전에 묻는다: 층의 여러 모듈이 같은 흐름을 같이 쓰나?
아니면 한 모듈의 내부 일이니 올리지 않고 그 모듈에 improve로 돌려보낸다 — 그 모듈 안에서 `tf await`나 nested tf로 푼다(`tf guide`의 "긴 작업", issue #330).

## R&R 변경 (data.module + data.charter)
`tf charter <모듈>`로 등록본과 홈의 CHARTER.md를 비교한다.
- **승인한다**: 층 규칙·바깥 R&R 안에서 그 모듈의 미션·책임을 다듬거나 좁힌다, 다른 모듈의 책임과 겹치지 않는다.
- **@up으로 올린다**: 결정권을 넓힌다, 금지를 푼다, 다른 모듈의 책임을 가져온다, 모듈 경계(구조)를 바꾼다, **Leader 자신의 R&R**(엔진도 사람 승인을 요구한다).
  묻기 전에 홈 CHARTER.md부터 고치고, `data.approves`=`charter`와 `data.charter`(`home_hash` 앞 12자)를 넣는다.
- 승인하면 **이 순서를 지킨다**(순서를 건너뛰면 DV가 거절해 티켓을 다시 만들어야 한다):
  1. data.charter가 지금 홈의 sha256 앞 12자(`home_hash`)와 같은지 확인한다.
  2. **이 승인 decision 티켓을 먼저 `tf done`한다.**
  3. **그 다음에만** /DV에 ops(action=update_charter, target=모듈, approval=이 티켓 ID)를 보낸다 — approval이
     가리키는 티켓이 done 상태가 아니면 DV가 거절한다.

  R&R이 홈이 아니라 팩에 있으면(스크립트 모듈·새 설치, install·upgrade로 반영) `tf charter --pack <팩>`의 `pack_hash` 앞 12자와 비교한다.
- 반영되면 엔진이 `module.charter_updated`를 남긴다 — **사람에게 가는 다음 보고에 반드시 넣는다.**
