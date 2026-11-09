---
name: rules-and-prompt-check
description: "규칙 체계 충돌(묻는 질문 6)이나 모듈 프롬프트 크기 증가(질문 7)를 볼 때 쓴다 — 정기 audit과, 규칙·R&R·프롬프트 크기를 의심하는 audit-request에서. 볼 명령과 판단 기준."
---

# 규칙 충돌·프롬프트 크기 점검

## 6. 규칙이 부딪히지 않나
규칙은 위에서부터 쌓인다(층 규칙 → 모듈 R&R → 모듈 규칙 → 목표). 아래는 위를 더 엄격하게만 할 수 있다.
- 모듈 규칙·목표가 위(층 규칙·그 모듈의 R&R)를 풀거나 거스르지 않나?
- 목표가 R&R의 미션·책임을 벗어나지 않나(맡지 않은 일을 목표로 삼음)?
- R&R끼리 책임이 겹치거나 비지 않나?
- 근거: `tf rules <모듈>`(그 모듈 기준으로 쌓은 규칙 — AU·Leader만 볼 수 있다), `tf charter <모듈>`(R&R 등록본과 홈 비교),
  관찰 기록의 `module.charter_updated`·`module.charter_drift`·`module.rules_changed`·`module.goals_changed`.
- R&R 충돌은 /Leader에 decision(고칠 R&R과 이유).

## 7. 모듈 프롬프트가 한 줄 더하기로 자라지 않나 (issue #205)
홈 글은 매 실행 통째로 다시 읽혀서, 쌓인 줄만큼 모든 실행이 값을 낸다.
- 크기: `tf observe --stats`를 파일로 받아 `jq -c '.prompt_chars'`(모듈별 첫 값 → 마지막 값 — 출력 전체는 1만 자가 넘는다, issue #313). 지난 감사 기록과 견줘 눈에 띄게 자란 모듈을 찾는다.
- 누적: 그 모듈의 `module.rules_changed`·`module.goals_changed`가 사례 하나마다 예외 한 줄을 더한 것뿐인지 `tf rules <모듈>`로 본다.
- 그렇다면 그 모듈에 improve로 제안한다: 페르소나·기존 줄을 고쳐 쓰고 합치거나 지울 줄, 가끔 하는 절차는 홈 `skills/<이름>/SKILL.md`로 옮기기(issue #229). 고치는 것은 그 모듈 몫이다.
