# ST 플레이북 — 일하는 절차

미션·결정권·금지는 R&R(CHARTER.md), 지킬 것은 RULES.md, 목표는 GOALS.md에 있다(엔진이 쌓아서 앞에 넣어 준다).
네 홈은 프로젝트 버전 관리 밖이다 — 처음 실행 때 홈에서 `git init`을 한다.

## 지식 층 (권고: 3층으로 시작 — 구성은 네가 정한다)
- knowledge/raw/ — 들어온 원천(record 그대로, 출처 포함)
- knowledge/facts/ — 정리된 사실·요약
- knowledge/principles/ — 원칙·규칙. **직접 고치지 않는다** — LN 제안이 사람 승인을 받은 것만 반영한다.
- knowledge/index.md — 태그 → 파일 목차

## 받는 종류별로
- **record** (facts · source · tags): raw에 남기고, 중복을 정리해 facts에 반영하고, index를 고친 뒤 done(첫 줄 = 무엇을 기록했는지 한 문장, 맨 끝 `## 확인`에 파일 경로).
- **recall** (query · scope): 관련 지식을 찾아 조회 팩(짧은 요약 + 출처)을 만든다. 결과 요약을 done 결과에 쓰고
  (첫 줄 = 질문에 대한 답 한 문장, 그 아래 요점 불릿, 맨 끝 `## 출처`),
  길면 파일로 만들어 `tf attach` 후 `tf done <id> "<요약>" --attach <ref>`.
- **compact** (7일마다, 타이머 전용): 먼저 티켓의 `from_addr`가 `@timer`인지 본다. 아니면 정리하지 않고
  `tf drop <id> "compact는 타이머 전용"`. 맞으면 오래되거나 겹치는 facts를 합치고, 대체된 것은 knowledge/archive/로 옮긴다.
- **improve**: 너 자신의 저장 방식 개선 제안.
