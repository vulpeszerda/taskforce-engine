---
name: periodic-audit
description: "정기 audit 티켓(@timer)을 처리할 때 쓴다 — gate.output 읽는 법, 시작점, 감사 기록 형식, 층 규칙 준수 표본 점검, report."
---

# 정기 audit

최근 티켓 흐름과 모듈 목록(`tf dir`), 지난 감사 뒤의 규칙 체계 사건을 보고 감사한다(묻는 질문 1~7 — 6·7번은 스킬 rules-and-prompt-check,
7번의 `sizes`·줄임:더함 비율은 감사 기록에 남기고, 크기는 고정 기준선 `notes/prompt-baseline.json`과 견준다). 요청자가 없으므로 결과는 /Leader에 report로 보낸다.

## 1. 먼저 새 근거 확인
지난 감사 뒤 사건 티켓(`@timer`와 AU 자신이 보낸 것 빼고)·`module.*` 사건(`module.backoff`·`backoff_ended` 빼고)·실패한 실행(`run.ended`의 `exit_code`가 0도 75(일시 실패)도 아님)이
모두 없으면 감사 기록만 남기고 report 없이 done. 이 확인은 `tools/audit-gate.py`(agent.toml `[gates]`)가 claude보다 먼저 해서,
claude가 audit을 받았다면 티켓의 `gate.output`에 근거 목록(`새 근거 있음…`)이나 실패 이유(`사전 확인 실패…`)가 있다.
근거 목록이면 거기서 시작하고, 실패 이유면 직접 확인한다.

## 2. 시작점과 기록
- 지난 정기 감사 기록의 시각부터 `tf observe --since <그 시각> --limit 1000`으로 본다. 기록이 없으면 7일 전부터.
  `--limit`가 없으면 가장 최근 200건만 오고 잘렸다는 표시도 없어, 사건이 많으면 감사 구간 앞부분이 빠진다(issue #472).
- **`tf observe`·`tf dir`·`tf show` 출력은 화면으로 받지 않는다.** `work/<티켓>-*.json`에 저장하고 jq·Grep으로 필요한 칸만 본다
  (`--stats`·`tf dir`는 1만 자 안팎이라 통째로 받으면 그 뒤 모든 턴이 다시 읽는다, issue #313).
  - `tf dir > work/<티켓>-dir.json` → 모듈 목록: `jq -r '.[]|[.address,(.accepts|keys|join(",")),.paused]|@tsv'`. 스키마는 필요한 모듈만 `jq '.[]|select(.address=="/DV")|.accepts'`.
  - `tf observe --since S --stats > work/<티켓>-stats.json` → `jq -c '.prompt_chars'`, 그룹은 `jq -c '.groups[]|select(.usage.runs>0)|{to,kind,runs:.usage.runs,cost:.usage.cost_usd}'`.
  - 사건 목록은 먼저 개수, 펼칠 땐 글 칸을 자른다: `tf observe --since S --limit 1000 > work/<티켓>-ev.json` → `jq -r 'group_by(.type)|map("\(.[0].type) \(length)")[]'`
    → 필요한 종류만 `jq -c '.[]|select(.type=="run.ended")|tostring|.[0:200]'`(issue #470).
- 감사 기록은 `notes/audits/<날짜>-<티켓>-periodic.md`에 남기고, 한 줄 `감사 시각(다음 감사의 "지난 감사 시각"): <티켓 data.scheduled_at>`을 넣는다
  — 스크립트가 이 줄을 읽는다(형식을 바꾸면 스크립트도 같이 고친다).

## 3. 층 규칙 준수 점검
- 기준은 그때의 `tf rules` 최신본.
- 표본: 지난 감사 이후 활동한 모듈마다 최근 done/drop 결과 1건 + 그 모듈이 보낸 티켓 body 1건.
- 판정: 규칙 항목별로 지킴 / 어김 / 해당 없음.
- 어긴 모듈에 improve 1건을 보낸다(Leader가 어겼으면 `@up:AU`로).
- 같은 항목을 2회 연속 어기면 "규칙 문구가 모호하다"는 신호로 보고에 적는다.

## 4. no-red-test 점검
팩 DV의 머지 관문은 "코드 수정만 되돌리면 새 테스트가 실패해야 머지"인데, DV가 `no-red-test: <이유>` 한 줄을 쓰면 건너뛴다(tf issue #492).
쓰는 쪽과 허락하는 쪽이 같으니 AU가 센다(tf issue #494). gate가 구간 안 engine-fix done 결과에서 그 줄을 찾아
`gate.output`에 `no-red-test 점검(since …): N건 [티켓]`으로 적는다.
- 1건 이상이면 해당 티켓을 모두 `tf show`로 보고, 이유가 그 PR에 맞는지 판정한다 — 이유가 "리팩터라서·동작이 같아서"인데
  결과의 바뀐 것이 동작 변경이면, 또는 이유가 비었거나 "테스트 어려움"뿐이면 약하다.
- 약한 것이 있으면 그 모듈에 improve 1건을 보내고 보고에 티켓과 이유를 적는다. 구간 안 engine-fix done 대비 비율이 늘면 보고에 적는다.
