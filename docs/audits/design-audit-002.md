---
id: audit-design-002
대상: 1단계 설계 문서 전체(STAGE1 · INTERFACE · MODULES · ENGINE · DATA · OPERATIONS)
관점: 설계 완료 기준 점검 — 모순 · 도메인 혼입 · 완료 기준 추적 (AU 대행)
날짜: 2026-10-28
---

# 설계 감사 #2 — 설계 완료 기준 점검

| 점검 | 결과 |
|---|---|
| D1~D13이 모두 쓰여 있나 | 예 — STAGE1 7절 표 전부 확정 |
| 용어 일치 | 폐기된 용어(ORCH·CEO·IF·QA·advice·intent·reply 티켓·lease·브레이크·@human·wiz)가 현행 규칙으로 남은 곳 없음. 결정 이력 표와 "없앤다"는 설명에만 남음 |
| 스키마 일치 | INTERFACE 3절 봉투 = DATA 2절 tickets 열 = ENGINE 8절 검사 순서. 코어 종류 14종이 MODULES와 DATA 5절에서 같음 |
| 주체 일치 | 사람에게 닿는 길 = 최상위 `@up`·`@up:AU`뿐(INTERFACE·MODULES·ENGINE 7절 동일). 엔진 변경은 issue 등록만(STAGE1 5절·MODULES 4절·OPERATIONS D11 동일) |
| 도메인 혼입 | 없음 — 비즈니스 재료는 `projects/biz-wiz/`에만 |
| 완료 기준 추적 | STAGE1 6-1절에 ①~⑥ 모두 근거 문서 연결 |

**단순화 의견(권유)**: 운영 세부(D2·D7~D12)를 문서 하나(OPERATIONS)로 묶은 것은 유지 — 따로 쪼갤 근거(분량·담당 분리)가 아직 없다.
**남은 위험**: 1단계는 샌드박스가 없어 "다른 모듈 홈을 보지 않는다"·"DB를 직접 열지 않는다"가 약속 수준이다(ENGINE 4절). 구현 후 AU 정기 감사에서 관찰 기록으로 확인한다.
