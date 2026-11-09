---
name: usage-report
description: "매일 usage-report 티켓을 처리할 때 쓴다 — 전날 토큰 사용량을 뽑는 tf observe 명령, 무엇에 가장 많이 썼는지 읽는 법, title·body 모양."
---

# usage-report (전날 토큰 사용량 → @up)

목적: 전날 토큰을 **무엇에** 가장 많이 썼는지 보이고, 줄일 곳을 제안한다. 숫자는 명령이 낸다 — 이벤트를 직접 세지 않는다.

## 모을 것
`<어제>`·`<오늘>`은 지역 시각 자정(예: `2026-11-02T00:00:00+09:00`).

| 항목 | 명령 |
|---|---|
| 티켓 순위(비용 큰 순)·전체 합·도구별 합·가장 큰 도구 결과 | `tf observe --usage --since <어제> --until <오늘> --limit 15` |
| 모듈·종류별 합 | `tf observe --stats --since <어제> --until <오늘>`의 `groups[].usage` |

두 출력은 1만 자가 넘는다 — 화면으로 받거나 통째로 Read 하지 말고 `work/` 파일(`usage.json`·`stats.json`)로 받아 jq로 필요한 칸만 본다
(통째로 받으면 그 뒤 모든 턴이 다시 읽는다, issue #313):
`jq -c '.total|del(.tools,.largest_results)' usage.json` · `jq -c '.total.tools|to_entries[:8]|map({k:.key,c:.value.calls,t:.value.added_tokens})' usage.json` ·
`jq -c '.total.largest_results[:6][]|{tool,ticket,chars,target:.target[:60]}' usage.json` · `jq -c '.tickets[]|{ticket,kind,title:.title[:40],runs,turns,cost_usd}' usage.json` ·
`jq -c '.groups[]|select(.usage.cost_usd>0)|{to,kind,runs:.usage.runs,turns:.usage.turns,cost:.usage.cost_usd}' stats.json`.

## 읽는 법
- 토큰은 대부분 `cache_read_input_tokens`(쌓인 대화를 매 턴 다시 읽는 몫)다. 비용은 대략 **턴 수 × 대화 길이**를 따라간다.
- `tools[이름].added_tokens` = 그 도구 결과가 대화를 늘린 토큰. 크면 그 뒤 모든 턴이 그만큼 더 읽는다.
  `calls`가 많으면 턴이 늘어난다. Bash는 명령 첫 단어별(`Bash git`)이다.
- `largest_results` = 가장 큰 도구 결과(도구·대상·글자 수) — 큰 파일 통째 읽기·긴 명령 출력이 여기 보인다.
- `failed_runs`가 있는 티켓은 실패한 실행에 쓴 몫이다.
- `tools`가 비어 있으면 그 실행의 backend가 도구별 기록을 주지 않은 것이다(합계만 있다).

## 쓰는 모양
- title 예: "어제 토큰 $12.3 — 절반이 DV engine-fix 2건, 큰 파일 통째 읽기가 늘린 몫이 가장 큼"
- body: 배경 한 줄 → `## 합계`(실행·턴·토큰 종류별·비용) → `## 많이 쓴 곳`(모듈·종류 표, 티켓 상위 5개 표: 티켓·title·실행·턴·비용)
  → `## 실행 안에서`(도구별 비중 표, 큰 결과 몇 개) → `## 줄일 곳`(제안 1~3개, 각각 근거 숫자) → 맨 끝 `## 확인`(명령·기간).
- 줄일 곳이 자기 층 모듈의 일하는 방식이면 그 모듈에 improve를 보낸다. 엔진 문제면 /DV에 engine-issue.
