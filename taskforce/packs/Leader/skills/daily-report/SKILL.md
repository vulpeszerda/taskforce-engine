---
name: daily-report
description: "매일 daily-report 티켓을 처리할 때 쓴다 — 모을 항목, 각 항목을 뽑는 tf observe 명령, title·body 모양."
---

# daily-report (매일 층 전체 보고 → @up)

아래 `<since>`는 어제 보고 시각이다.

## 모을 것
| 항목 | 어디서 |
|---|---|
| 오늘 처리량·막힌 일·결정 대기 | `tf observe --stats --since <since>`, 열린 티켓 |
| **네가 직접 내린 결정 목록**(direct_decisions) | 오늘 done 한 decision |
| **R&R 변경** — 모듈·승인 티켓·요약 | `tf observe --type module.charter_updated --since <since>` |
| 규칙·목표 변경 — 한 줄씩 | `module.rules_changed`·`module.goals_changed` |
| tf 버전이 바뀌었거나 업그레이드가 실패했으면 한 줄 — "tf 버전 a → b" 또는 "tf a → b 실패: 이유(되돌림 여부)", 앞 7자 | `tf observe --type engine.upgrade --since <since>`의 `engine.upgraded`·`engine.upgrade_failed` |
| DV가 done 한 머지 — 한 줄씩(DV는 할 일이 없는 머지를 report하지 않는다) | `tf observe --type ticket.transition --since <since>`에서 by=/DV인 done |
| 팩 형식 자동 반영(`pack_contract` incident)·notes/에 "정기 보고에 넣기"로 적어 둔 것 | notes/ |
| **순 복잡도 추세** — 층 규칙 글자 수 · 모듈별 `prompt`(홈 글 합) · tf 코드 줄 수: 오늘 값과 첫 기록·7일 전 대비 증감. 매일 `{at, sizes}` 한 줄을 `notes/complexity.jsonl`에 더하고 거기서 견준다(issue #342) | `tf observe --stats`를 파일로 받아 `jq -c '.sizes'` |

`tf observe` 출력은 길다 — 화면으로 받거나 통째로 Read 하지 말고 `work/` 파일(`stats.json`·`transitions.json`)로 받아 jq로 필요한 칸만 본다
(통째로 받으면 그 뒤 모든 턴이 다시 읽는다, issue #313·#460):
`jq -c '.total|del(.usage)' stats.json` · `jq -c '.groups[]|{to,kind,received,open,outcomes}' stats.json` ·
`jq -c '.[]|select(.by=="/DV" and .to=="done")|{at,ticket}' transitions.json`.

## 쓰는 모양
- title 예: "오늘 12건 처리, 사람 결정 1건 대기 — tf issue 판정 기준 변경"
- body: `## 처리한 일` · `## 막힌 일` · `## 결정 대기` · `## 내가 내린 결정` · `## R&R·규칙 변경` · `## 순 복잡도` · 맨 끝 `## 확인`
- HTML 보고서·공유 링크는 층 규칙의 "사람(@up)에게 가는 보고 형식"을 따른다.
