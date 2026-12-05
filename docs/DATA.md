# D4 데이터 계약 (초안)

> 엔진이 저장하고 주고받는 데이터의 모양. 인터페이스(INTERFACE.md)의 봉투와 엔진(ENGINE.md)의 저장소를 필드 단위로 정한다.
> **범위는 엔진의 데이터와 코어 모듈 종류의 body뿐이다.** 지식 층 구성·모듈 운영 노트·감사 리포트 양식은 각 모듈 내부 일이라 여기서 정하지 않는다(T-0019·T-0034).
> 승인: **T-0089 결정 대기**. 공유본: `docs/html/data.html`

## 1. 식별자

| 무엇 | 형식 | 예 | 규칙 |
|---|---|---|---|
| 티켓 ID | `<인스턴스>.` + 받는 쪽 접두어 + `-` + 연번(0 채우기 없음) | `moonlet.AU-123`, `tftf.UP-12` | 인스턴스 = `config.toml`의 `instance`. 접두어 = 받는 모듈의 매니페스트 `prefix`(없으면 모듈 ID 대문자), `@up`·`@up:AU`는 `UP`. 접두어마다, 층마다 따로 센다(meta `tseq:<접두어>`). 조회는 접두어 없는 줄임(지금 인스턴스로 본다)도 받고, 다른 인스턴스 접두어는 거절한다. 옛 형식 `T-000123`(인스턴스 접두어 없음)은 바꾸지 않고 함께 쓴다(issue #36·#326) |
| 주소 | `/` + 모듈 ID | `/Leader`, `/M3` | 그 층 안에서만 뜻이 있다 |
| 실행 ID | `R-` + 연번 | `R-004512` | 층마다 따로 |
| 실행 토큰 | 무작위 32바이트(hex) | — | 실행마다 새로, 끝나면 무효. 로그·티켓에 남기지 않는다 |
| trace | `<층 경로>:<티켓 ID>` — 처음 생긴 티켓 기준 | `/M3/a:tftf.T-000017` | 거울·블로커·올리기를 거쳐도 그대로 이어진다 |
| 첨부 | `sha256:` + 해시 | `sha256:9f2c…` | 내용이 같으면 같은 참조 |

## 2. 티켓 저장소 (`.taskforce/tickets.db`, SQLite)

### tickets — 봉투(INTERFACE 3절) 그대로

| 열 | 타입 | 설명 |
|---|---|---|
| `id` | TEXT PK | `moonlet.AU-123` (옛 티켓은 `T-000123`, 인스턴스 접두어 없음) |
| `from_addr` · `to_addr` | TEXT | 보낸 주소(엔진이 기입, `@timer`·`@engine`·`@self` 포함) · 받는 주소(주인) |
| `queue` | TEXT | `inbox` / `backlog` — 보낸 주소에서 엔진이 정함(남 → inbox, `@self`·`@timer` → backlog) |
| `kind` | TEXT | 받는 쪽이 선언한 종류 |
| `priority` | TEXT | `P0`~`P3` |
| `status` | TEXT | `todo` · `doing` · `done` · `dropped` · `cancelled` |
| `title` | TEXT | 한 줄 요약(80자까지, issue #105) |
| `body` | TEXT | 마크다운 본문 |
| `data` | JSON | 기계용 값 — 받는 쪽 스키마로 검증된 내용(issue #105 이전의 `body`) |
| `result` | TEXT | 완료·포기 요약(주인이 적음) |
| `trace` | TEXT | 1절 형식 |
| `deadline` | 시각 | 선택 |
| `run_id` | TEXT | doing일 때 잡고 있는 실행 |
| `fail_count` | INT | 실행 실패 횟수(2면 dropped) |
| `superseded_by` | TEXT | 대체된 경우 새 티켓 ID |
| `mirror_of` | TEXT | 연결부가 만든 거울이면 반대편 티켓(바깥 층 경로 포함) |
| `progress` · `progress_at` | TEXT · 시각 | doing 중 "지금 하는 일" 한 줄(최대 200자, 줄바꿈 없음)과 갱신 시각 — 주인이 `progress`로 씀, 끝나면 비움. 이력은 log의 `progress`(issue #37) |
| `fyi` | INT | 1이면 응답이 필요 없는 알림 — 받는 모듈을 깨우지 않고 다음 실행에 함께 넘긴다(issue #258) |
| `created_at` · `started_at` · `updated_at` | 시각 | `started_at`은 처음 doing이 된 때(꺼내는 순서에 씀) |

### 관계 테이블

| 테이블 | 열 | 뜻 |
|---|---|---|
| `blockers` | `ticket_id` · `blocker_id` · `resolved_at` · `outcome` · `close_on_done` · `after` | 티켓이 기다리는 티켓들. `outcome` = 블로커가 끝난 상태(done/dropped/cancelled). `close_on_done` = 1이면 블로커가 done일 때 기다리던 티켓을 그 결과로 닫는다(issue #280). `after` = 보낸 쪽이 만들 때 건 순서(`tf send --after`, issue #281) |
| `refs` | `ticket_id` · `ref_id` | 전제 티켓(4-2절) |
| `ticket_attachments` | `ticket_id` · `hash` · `name` | 티켓에 붙은 첨부 |
| `log` | `ticket_id` · `seq` · `at` · `type` · `data`(JSON) | 티켓에 붙는 사건 — 아래 표 |
| `thread` | `ticket_id` · `seq` · `at` · `author` · `type` · `text` | 진행 스레드(issue #46) — 사람이 읽는 글을 시간순으로 이어 쓴다. 아래 표 |

**log 사건 종류**

| type | 언제 | data |
|---|---|---|
| `blocker_resolved` | 블로커 하나가 끝남 | 블로커 ID · outcome · result · 첨부 참조 |
| `deadline_passed` | 이 티켓 또는 블로커의 기한이 지남 | 대상 ID |
| `premise_changed` | refs가 가리키는 티켓이 취소·포기·대체됨 | 대상 ID · 무엇이 바뀌었나 |
| `paused` | 보낸 쪽·Leader·사람이 `pause`(issue #384) | by · reason · parent(함께 멈춘 하위 티켓이면 그 위 티켓) |
| `resumed` | 같은 쪽이 `resume` | by · reason · paused_sub_tickets(아직 멈춘 하위 티켓) |
| `edited` | 같은 쪽이 `edit`(옛 `amend` 대신) | by · fields · before(고치기 전 값) |
| `cancel_request` | doing 중에 `cancel`(도는 `tf await`는 엔진이 보고 명령을 끝낸다, issue #462) | 이유 |
| `run_failed` | 잡고 있던 실행이 비정상 종료·생존 끊김 | 실행 ID · 종료 코드 · `failure`(실행 요약의 실패 종류, 없으면 null) |
| `progress` | 주인이 진행 상태를 갱신함 — 갱신마다 하나씩 쌓여 이력이 된다 | `text`(그때의 한 줄) |

**진행 스레드(thread)** — log가 기계가 읽는 사건이라면, thread는 사람·모듈이 읽는 글이다(issue #46).
`seq`는 티켓 안 순번, 한 번 붙인 항목은 고치거나 지우지 않는다(이어 쓰기만). `text`는 여러 줄 마크다운, 최대 4000자.

| type | author | 언제 |
|---|---|---|
| `note` | 주인·보낸 쪽 모듈, 사람(`@outer`) | `tf note` · `taskforce ticket note` · 대시보드 |
| `progress` | 주인 | `tf progress` 할 때마다 같은 한 줄이 붙는다 |
| `system` | `@engine` | 꺼냄(실행 시작), 실행이 끝났는데 doing이라 내려놓음, 끝남(상태 전이·결과), 블로커가 걸림·풀림, 기한 지남, 참고 티켓 취소, 취소 요청, 실패 n회째·포기, 엔진 재시작으로 실행 잃음 |
| `error` | `@engine` | 잡고 있던 실행이 실패함 — 실행 ID · 종료 코드 · 실패 종류(실행 요약의 `failure`, 없으면 "알 수 없음") · 에러 메시지(실행 요약의 `error`, 없으면 stderr 끝부분, 최대 2000자). 엔진이 끊었으면(시간 제한·생존 신호) 그 이유가 앞에 붙는다 |

### 실행·모듈

| 테이블 | 열 |
|---|---|
| `runs` | `id` · `module` · `mode` · `token_hash` · `started_at` · `last_alive_at` · `ended_at` · `exit_code` · `status`(running/ok/failed/lost) · `summary`(JSON) |
| `modules` | `id` · `version` · `manifest`(JSON) · `registered_at` · `active` |
| `timers` | `module` · `name` · `schedule` · `next_at` |
| `attachments` | `hash` · `size` · `mime` · `created_by` · `created_at` · `name`(올릴 때의 파일 이름, issue #143) — 파일은 `attachments/<hash>` |

- 토큰은 해시만 저장한다(원문은 실행 환경변수에만).

## 3. 관찰 기록 (`.taskforce/events.jsonl`)

한 줄에 사건 하나, 덧붙이기만 한다. 보드·보고·AU 감사는 여기서 읽는다.

```json
{"seq":4512,"at":"2026-10-28T09:00:00+09:00","type":"ticket.transition","ticket":"T-000123","from":"todo","to":"doing","by":"/ST","run":"R-004512"}
```
- `seq`(issue #45): 층 안에서 사건마다 1씩 늘어나는 순번. 구독(`taskforce watch`·`subscribe`)이 어디까지 받았는지 이 번호로 이어 간다.
  순번이 생기기 전 줄에는 없다. 보존 정리는 마지막 줄을 늘 남겨 순번이 이어지게 한다.

| type | 추가 필드 |
|---|---|
| `ticket.created` | ticket · from · to · kind · priority · trace |
| `ticket.rejected` | from · to · kind · reason(검사기가 거절한 이유) |
| `ticket.transition` | ticket · from · to(상태) · by · run |
| `ticket.changed` | ticket · by · fields(edit·supersede·에이징) |
| `ticket.progress` | ticket · by (한 줄 내용은 싣지 않음 — 티켓의 `progress`·log에서 읽는다) |
| `ticket.note` | ticket · thread_seq · author · note_type(`note`·`error`) · first_line(첫 줄, 120자까지 — 전문은 저장소의 thread). `system`·`progress` 항목은 이미 같은 사건(`ticket.transition`·`ticket.progress` 등)이 있어 내지 않는다(issue #46) |
| `blocker.resolved` | ticket · blocker · outcome |
| `blocker.human_wait` | ticket · path — 기다리던 블로커가 (건너서) 사람 결정(@up) 뒤에 섬. 그 티켓 스레드에도 system 노트(issue #176) |
| `run.started` · `run.ended` · `run.lost` | run · module · (exit_code · summary · reason). 실패한 `run.ended`에는 failure(실행 요약의 실패 종류) · error(메시지 앞 200자)도. 쉬는 중 사전 확인만 돌린 `run.started`에는 gate(티켓)(issue #464) |
| `run.permission_denied` | run · module · ticket · denials(`tool`·`target`). 실행 요약에 `usage.permission_denials`가 있으면 `run.ended` 뒤에 — 처리한 첫 티켓 스레드에도 `error` 항목 "사람이 해야 함: <도구> <대상>"을 남긴다. 티켓 상태는 바꾸지 않는다(issue #413) |
| `run.timeout` · `run.start_failed` | run · module · reason (timeout) |
| `timer.fired` | module · name |
| `timer.skipped` | module · name · ticket(아직 열린 같은 @timer 티켓) |
| `deadline.passed` | ticket |
| `incident` | module · run · reason |
| `alarm.sent` | key(넘은 기준) · note(집계) — 사건 경보로 /LN에 signal을 보냄(issue #341) |
| `module.registered` · `module.installed` · `module.deactivated` | module · version (pack · replaced · schema_warnings) |
| `module.paused` · `module.resumed` | module · by · reason |
| `module.model_set` | module · by(`@outer`) · before·after(각각 backend·model·effort, None = 기본) · user · via · all(`set-all`이면 true). 사람이 `taskforce module set-model`·`set-all`로 agent.toml 맨 위 값을 바꿈(issue #382·#432) |
| `module.refreshed` · `module.contract_drift` · `module.contract_updated` · `module.upgraded` | module · (fields · by · reason · approval · schema_warnings) |
| `module.pack_files_updated` | module · files · by — 코어 팩이 바꾼 파일을 팩 그대로인 홈에 덮어씀(issue #317). `merged` = true면 팩과 다른 홈에 겹치지 않는 팩 변경을 3방향 병합함(issue #425) |
| `attachment.stored` | ref · size · by · new (내용은 싣지 않음) |
| `rules.inherited` | chars |
| `engine.started` · `engine.stopped` · `engine.restart_requested` · `engine.restarting` | (layer · hooks · by · reason · signal) |
| `engine.housekept` · `engine.backup` | (정리 수 · file) |
| `hook.failed` · `hook.paused` · `hook.resumed` | hook · (event_type · ticket · reason · failures · seconds · skipped) |
| `human.via_hub` | via(`hub`, 또는 `taskforce ticket … --via <이름>`의 이름) · action(answer·send·cancel·note·pause·resume·edit) · ticket · module · user(허브 로그인 — 비밀번호면 `password`, Cloudflare Access면 이메일 / `--user` 값). 다른 창구를 거친 사람 처리 — 대시보드 허브(issue #49)·명령줄을 부르는 다른 프로그램(issue #79) |

- 내용(body·result)은 기록하지 않는다 — 크기·비밀 노출을 피하고, 필요하면 티켓 ID로 저장소에서 읽는다.
- **흐름 지표**(issue #179): `tf observe --stats [--since ISO] [--until ISO]`(Leader·AU, API `flow(since?, until?)`)는 이 기록을
  받는 쪽·종류별로 집계해 돌려준다. 기간 안에 만들어진 티켓만 센다(시간은 분).

  | 칸 | 뜻 |
  |---|---|
  | `received` · `open` | 받은 수 · 아직 안 끝난 수 |
  | `wait_min` (p50·p90·n) | 생성 → 첫 꺼냄(`todo → doing`) |
  | `lead_min` (p50·p90·n) | 생성 → 끝(done·dropped·cancelled) |
  | `run_min` | `doing`에 머문 시간의 합 |
  | `rewakes` | 두 번째부터의 꺼냄(블로커 해소·재시도로 다시 돈 수) |
  | `outcomes` | 끝난 상태별 수 + `run_failed`(실패한 실행 수) |
  | `rejected` | 보내기 거절(`ticket.rejected`)의 이유별 수 — 형식·권한 거절이 여기 |
  | `usage` | 기간 안에 끝난 실행(`run.ended`)의 수(`runs`)와 실행 요약 `usage`의 합 — `input_tokens`·`output_tokens`·`cache_read_input_tokens`·`cache_creation_input_tokens`·`cost_usd`·`turns`. `failed`는 실패(한도 포함)로 끝난 실행의 수·비용(issue #195) |

  실행은 처리한 첫 티켓(`summary.handled`)의 받는 쪽·종류에 묶는다(기간 전에 만든 티켓이어도). 티켓이 없는 실행은 (모듈, `kind` = `null`)로.
  `groups`는 `run_min`이 큰 순서, `total`은 받은 수·run_min·거절·usage 합계.
  `prompt_chars`는 모듈별(`/ID`) 시스템 프롬프트 글자 수의 기간 첫 값·마지막 값(`{"first","last"}`) — 실행 요약에 `prompt_chars`를 남긴 실행만 센다.
  모듈 규칙·플레이북이 한 줄 더하기로 자라는지 AU가 정기 감사에서 본다(issue #205).
  `sizes`는 기간과 상관없이 지금의 글 크기(issue #342) — `rules`(층 규칙 글자 수: `inherited`·`local`), `modules`(모듈별 홈 글 글자 수:
  `CHARTER.md` 등록본·`RULES.md`·`GOALS.md`·`MODULE.md`, 그 합 `prompt`, `skills/*/SKILL.md` 합 `skills` — 글이 없는 모듈은 뺀다),
  `code_lines`(설치된 tf 패키지의 `.py` 줄 수). 모듈은 서로의 홈을 못 읽으니 AU·Leader는 이 값을 고정 기준선·절대 상한과 견준다.
- **티켓별 사용량**(issue #255): `tf observe --usage [--since ISO] [--until ISO] [--limit N]`(Leader·AU, API `usage(since?, until?, limit?)`)는
  기간 안에 끝난 실행(`run.ended`)의 `usage`를 처리한 첫 티켓(`summary.handled`)별로 합한다(티켓 없는 실행은 모듈별, `ticket` = `null`).
  `tickets[]`는 `cost_usd`가 큰 순서로 N개(기본 200) — `ticket`·`to`·`kind`·`title`·`trace`·`runs`·`failed_runs`·토큰 칸·`cost_usd`·`turns`·`tools`.
  `total`은 같은 칸의 전체 합과 `tickets`(티켓 수)·`largest_results`(가장 큰 도구 결과 10개, `ticket` 포함). 코어 Leader 팩의 매일 타이머 `usage-report`가 쓴다.

## 4. 실행 요약 (모듈 → 엔진, stdout 마지막 줄, 선택)

```json
{"handled":["T-000123"],"note":"한 줄 메모","usage":{"agent":"claude","input_tokens":12000,"output_tokens":3400}}
```
- `usage`는 선택이다. 1단계는 모으기만 하고 막지 않는다(T-0061) — SDK 러너가 채운다.
  claude 러너는 `input_tokens`·`output_tokens`·`cache_read_input_tokens`·`cache_creation_input_tokens`·`cost_usd`·`turns`와,
  CLI가 모델별로 나눠 주면 `models`(모델 → 같은 토큰 칸·`cost_usd`, 하위 에이전트 몫 포함)를 남긴다(issue #195).
  도구를 썼으면 `tools`(도구 이름 → `calls`·`added_tokens`, Bash는 명령 첫 단어별 `Bash git`)와 `largest_results`
  (가장 큰 도구 결과 5개: `tool`·`target`(경로·명령 앞 80자)·`chars`)도 남긴다(issue #255). `added_tokens`는 도구 결과가 들어간 뒤
  다음 턴 입력(input + cache_read + cache_creation)이 늘어난 만큼을 그 사이 결과들에 글자 수 비율로 나눈 값이다.
  허용 목록(`allowed_tools`)에 안 맞아 "requires approval"로 막힌 호출이 있으면 `permission_denials`(앞 5개: `tool`·`target`
  (명령·경로 앞 300자))도 남긴다(issue #390). 허용 규칙은 명령 글자 전체에 맞춰 보므로 `Bash(python3 x.py:*)`가 있어도
  `cd … && python3 x.py`·`python3 x.py 2>&1 | tail` 처럼 다른 부분이 붙으면 막힌다 — "같은 명령이 한 번만 막혔다"면 이 원문을 맞대 본다.
  엔진은 이 값을 `run.permission_denied`와 처리한 첫 티켓 스레드(`error`)에 "사람이 해야 함"으로 옮긴다(issue #413).
  다른 backend는 이 기록을 주지 않아 `tools`가 없다.
- `model`(선택, issue #194): 그 실행이 실제로 쓴 모델. SDK 러너가 agent.toml `[models]`(받는 종류별) → `model` → `TF_AGENT_MODEL` 순서로 고르고,
  아무것도 없으면 `null`(CLI 기본)이다. `run.ended`의 `summary`에 그대로 남는다.
- `prompt_chars`(선택, issue #205): 그 실행의 시스템 프롬프트 글자 수(쌓은 규칙 + 플레이북 + tf 안내). SDK 러너가 채우고, 흐름 지표가 모듈별로 보인다.
- 실패했을 때(선택, issue #46): `failure` = 실패 종류 `quota`(사용량 한도)·`auth`(인증)·`network`·`busy`(기기 전체 Claude 세션이 다 참, issue #247)·`stall`(멈춤)·`crash`·`other`,
  `error` = 에러 메시지(최대 2000자). SDK가 나누고, 엔진은 판단 없이 잡고 있던 티켓 스레드의 `error` 항목과 `run.ended`에 옮긴다.
  ```json
  {"handled":["DV-12"],"note":"…","failure":"quota","error":"Claude usage limit reached …","retry_after":3600}
  ```
- `retry_after`(선택, issue #48): 종료 코드 75(환경 실패)로 끝날 때, 몇 초 뒤에 다시 깨우면 되는지. 없으면 엔진이 1분부터 두 배씩 쉰다(INTERFACE 7절).
- 실행의 stdout·stderr 전문은 `.taskforce/runs/<실행 ID>.out|.err`에 있고 `taskforce logs`·API `logs`로 본다(그 실행의 모듈·Leader·AU·사람만).

## 5. 코어 종류의 body (D3 MODULES 기준)

스키마는 JSON Schema로 모듈이 관리한다(`schemas/<kind>.json`). 아래는 필수 필드만 적은 요약이다.

엔진은 JSON Schema의 일부만 검사한다(`taskforce/schema.py`): `type` · `required` · `properties` · `items` · `enum` · `minLength` · `maxLength` · `anyOf`.
`anyOf`는 하위 스키마 중 하나라도 통과하면 통과다 — 예: `{"anyOf": [{"required": ["issue"]}, {"required": ["directive"]}]}`는 둘 중 하나를 꼭 채우게 한다.
설명용 키워드(`$schema` · `$id` · `$comment` · `title` · `description` · `default` · `examples`)는 무시해도 된다.
그 밖의 키워드(`pattern`, `maxItems`, `additionalProperties` 등)는 검사되지 않는다 — install·upgrade·update-contract 때
관찰 기록(`module.installed`·`module.upgraded`·`module.contract_updated`)과 결과의 `schema_warnings`로 알려 준다.
받는 형식은 스펙으로 남긴다(issue #185): `@timer` 전용 종류와 엔진 기본 `improve`를 뺀 모든 받는 종류는 `"type": "object"` 스키마와
`required`(필수 칸 목록, 없으면 `[]`)를 적는다. 없으면 같은 `schema_warnings`로 알려 준다.

| 종류 | 받는 곳 | 필수 | 선택 |
|---|---|---|---|
| `directive` | Leader | `text` | `refs` |
| `decision` | Leader·사람 | — | `question` · `recommendation` · `reasons`(글 또는 목록) · `options[]` · `attachments` |
| `report` | Leader·사람 | — | `summary` · `period` · `items[]` · `direct_decisions[]`(Leader 정기 보고) |
| `relay` | Leader·사람(`@up`) | `instance`(받을 인스턴스) · `text`(그대로 넘길 지시문) | `kind`(넘길 종류, 기본 `directive`) — 다른 인스턴스로 넘겨 달라는 중계 부탁 전용(issue #504) |
| `incident` | Leader | `module` · `reason` | `run` · `ticket` |
| `improve` | 모든 모듈 | — | `observation` · `suggestion` · `evidence[]`(티켓·사건 참조) |
| `audit-request` | AU | — | `target` · `suspicion` |
| `design-request` | AR | — | `need` · `evidence[]` |
| `build` | DV | `approval`(승인 결정 티켓 ID) · `design`(첨부) | — |
| `engine-issue` | DV | — | `title` · `problem` · `evidence[]` |
| `ops` | DV | `action` · `target` | — |
| `record` | ST | `facts[]` · `source` | `tags[]` |
| `recall` | ST | `query` | `scope` — 결과는 조회 팩 첨부 |
| `signal` | LN | `type`(result/feedback/retro) | `subject`(티켓 참조) · `note` |
| (구독 이름) | 구독한 모듈 | — | `scheduled_at`(엔진이 채움) |

## 6. 사람 창구의 답변 형식 (1단계)

결정 보드의 "답변 모아 복사"가 만드는 텍스트 — Leader가 받아 해당 티켓을 처리한다.
```
결정 보드 답변
- T-000123 | 채택 | 코멘트
- T-000124 | 수정 채택 | 어떻게 고칠지
```
선택값은 티켓마다 정해진다(`taskforce/humanboard.py`의 `choices(t)`, 대시보드 inbox의 `choices`, issue #131):

| 티켓 | 선택값 |
|---|---|
| decision, `data.options` 있음 | 각 안(`<id>: <label>`, 추천 안엔 ` (추천)`) · `기각` · `보류` · `다른 방향`* |
| decision, `data.options` 없음 | `채택` · `수정 채택` · `기각` · `보류` |
| decision, `data.human_task: true`(사람에게 맡긴 일, issue #148) | `했어요` · `결과 붙임`* · `못 해요`* · `보류` |
| report | `확인` · `다시 해 줘`* · `후속 지시`* |
| relay(중계 부탁, issue #504) | `넘겼어요`*(코멘트에 받은 쪽 티켓 ID) · `못 넘겨요`* |

\* 코멘트가 있어야 받는다. 안은 id만 적어도 된다(`- UP-13 | B | 코멘트`). 결과에는 `<id>: <label> — 코멘트`로 남는다.
report에 단 코멘트는 고른 값과 함께 Leader에게 피드백 지시(directive)로 간다.

`data.options` 형식(decision, 안 2~4개): `[{"id": "A", "label": "<한 줄 요약>", "effect": "<고르면 무엇이 달라지나>", "recommended": true}, …]`
— `id`·`label`은 필수, 추천 안 하나에만 `recommended: true`.

`data.human_task: true`(decision): 비교할 안 없이 사람이 직접 해야 하는 일(명령 실행·재설치·확인 등)을 맡길 때 쓴다.
`채택`은 "그 안으로 하자"일 뿐 "했다"가 아니라서 따로 둔다. 이 표시가 있으면 `options`보다 먼저다.

`@up decision`에는 사람이 고를 것이 있어야 한다 — `tf send`는 `data.options`(2개 이상) · `data.question` · `data.human_task`가
모두 없으면 거절하고, `human_task`인데 `data.instance`가 있으면 "다른 인스턴스로 넘길 일은 `relay`"라며 거절한다(issue #504).

`relay`(`@up`): 다른 인스턴스에 `data.text`를 그대로 넘겨 달라는 부탁. 고를 것이 없으므로 사람 창구(사람 inbox를 처리하는 세션)가
사람에게 묻지 않고 `data.instance`에 `data.kind`(기본 `directive`)로 넘긴 뒤 `넘겼어요 | <받은 쪽 티켓 ID>`로 답한다.
넘길 수 없으면 `못 넘겨요 | <이유>`. 안쪽 층의 `relay`는 바깥 Leader에 같은 종류로 올라간다(코어 팩 Leader가 받는다).

## 7. 열린 점

- 보존 기간(관찰 기록·첨부를 언제 지우나) — D12.
- 지식·감사 리포트 양식 — 각 모듈 내부.
