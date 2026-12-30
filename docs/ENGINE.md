# D5 엔진 설계 (확정, T-0087)

> 엔진 = 인터페이스 `taskforce/1`(INTERFACE.md)을 **집행하는 코드**. 판단하지 않는다(T-0069) — 봉투 검사·상태 전이·전달·실행·기록만.
> 엔진 코드는 별도 레포 `taskforce-engine`에 두고, 엔진 문제는 issue로 올리고, 플랫폼 DV가 PR로 고쳐 자동 머지한다(T-0072 → T-0101).
> 승인: **T-0087 채택**. 공유본: `docs/html/engine.html`

## 1. 한 층 = 엔진 프로세스 하나

- 엔진은 **한 층의 티켓 프로젝트 하나**를 맡는다(층마다 독립, INTERFACE 8절). 층 0은 `taskforce run --project <경로>`로 띄운다.
- 안쪽 층은 그 모듈이 자기 홈에서 **같은 엔진**(SDK에 포함)을 띄운다. 바깥과는 연결부(9절)로만 이어진다.
- 엔진 하나가 하는 일은 아래 9개 구성요소가 전부다. 어느 것도 LLM을 부르지 않는다.

## 2. 구성요소

| # | 구성요소 | 책임 | 인터페이스 근거 |
|---|---|---|---|
| ① | **티켓 저장소** | 티켓·블로커·refs·log의 단일 원천. 모든 변경은 트랜잭션 하나로 | 3절 봉투 |
| ② | **티켓 API** | 모듈이 부르는 유일한 통로. 토큰으로 신원 확인 → 검사기 → 전이 | 5절 API |
| ③ | **검사기** | 봉투·스키마 검사, 주소 규칙(`@up`은 Leader만·`@up:AU`는 AU만·`@peer:<인스턴스>`는 최상위 Leader의 directive만, 설정 `peers`에 있는 곳만), 권한(주인·보낸 쪽·Leader) | 1·3·4절 |
| ④ | **전이기** | 상태 전이, 블로커 해소 + 결과를 기다리는 티켓 log에 복사, `refs` 전제 변경 알림, `supersede`. 전이마다 그 티켓의 진행 스레드에 `system` 항목 | 4·4-2절 |
| ⑤ | **레지스트리** | 매니페스트 등록·검증, 디렉터리(모듈 목록·받는 종류·스키마) | 2절 · 6절 디렉터리 |
| ⑥ | **실행기** | 꺼낼 티켓이 있는 모듈을 깨움 — oneshot은 프로세스 실행, daemon은 알림. 실행 토큰·환경변수 주입, 종료 코드·요약 수집, 동시 실행 상한 | 7절 실행 규약 |
| ⑦ | **하트비트** | 시계는 하나. 매 박자에 3절 순서대로 처리 | 4-1절 시간 |
| ⑧ | **첨부 저장소** | 내용 해시로 저장, 변경 불가. 보낸 티켓의 상대만 읽기 | 6절 첨부 |
| ⑨ | **관찰 기록** | 모든 전이·실행·이상을 덧붙이기만 하는 이벤트 로그로. 보드·보고·AU 감사의 근거. 설정한 훅에 사건을 전달(5-1절) | 9절 관찰 |

연결부(⑩)는 별도 구성요소가 아니라 **바깥 엔진에게는 모듈, 안쪽 엔진에게는 바깥**인 얇은 어댑터다(9절).

## 3. 하트비트 — 한 박자에 하는 일 (순서 고정)

```
1. timer     — 때가 된 [[timers]] 구독마다 @timer 티켓을 그 모듈 backlog에
               (같은 구독의 @timer 티켓이 아직 todo·doing이면 만들지 않고 timer.skipped만 기록.
               같은 티켓 때문에 연속 2번 건너뛰면 @engine이 Leader에 incident 한 번 — issue #532.
               모듈이 사용량 한도(quota)로 쉬는 중이고 그 티켓이 블로커 없는 todo면 횟수에 세지 않는다 — issue #547)
2. 시간 사건 — deadline 지난 티켓: "기한 초과" log + 기다리는 티켓을 한 번 깨움
               대기가 길어진 todo: 에이징(우선순위 한 단계, 최대 P1)
               사건 경보: 15분 안에 같은 (module, reason) incident 5회 · dropped 10건 ·
               실행 20회 이상 중 실패가 절반 넘음 — 하나라도 넘으면 /LN(있을 때만)에 signal,
               넘는 동안은 한 번만(벗어났다 다시 넘으면 새로, issue #341)
3. 생존 확인 — 생존 신호가 3번 끊긴 실행: 실패 1회로 세고 그 실행이 잡은 티켓을 todo로
               (2회째면 dropped + @engine이 그 층 Leader에 incident)
4. 디스패치  — 꺼낼 티켓(블로커 없음)이 있는 모듈마다 실행기가 깨움(동시 실행 상한 안에서)
5. 기록      — 이번 박자의 사건을 관찰 기록에
```
- 박자 간격 기본 30초(D12에서 조정). 티켓 API 호출로 생긴 전이는 박자를 기다리지 않고 즉시 처리한다 — 하트비트는 **시간이 지나서 생기는 일**만 맡는다.
- 시간 기준: 정기 일정은 벽시계, 에이징·생존 확인은 엔진 가동 시간(정지 시간 제외).

## 4. 티켓 API — 전송 방식

- **로컬 HTTP(JSON)** — 엔진이 층마다 유닉스 소켓 하나를 연다. 실행 시 `TF_API`로 주소를, `TF_TOKEN`으로 이번 실행 토큰을 준다.
- 같은 API를 감싼 **CLI `tf`**를 함께 제공한다(`tf take`, `tf done`, `tf send …`) — 셸 스크립트 모듈도, LLM 에이전트도 쉽게 쓴다.
- 토큰은 실행마다 새로 만들고 실행이 끝나면 무효. 토큰 → (모듈 주소, 실행 ID) 매핑으로 `from`과 권한을 엔진이 정한다(사칭 불가).
- **왜 서버를 두나** — 모든 변경이 검사를 거치는 통로를 하나로 모으고, 나중에 여러 기계·샌드박스로 갈 때 모듈 쪽 사용법을 바꾸지 않기 위해서다.
  1단계는 샌드박스가 없어 모듈이 DB 파일을 직접 여는 것까지 막지는 못한다 — 보호는 "실수 방지" 수준이고, 대신 구조를 미리 맞춰 둔다(2026-10-28 검토, 유지).

## 5. 저장 — 층의 모든 상태는 그 층 홈 안에

```
<project>/.taskforce/
├── tickets.db        # ① 티켓 저장소 (SQLite — 티켓·블로커·refs·log·진행 스레드·실행·토큰)
├── runs/             # ⑥ 실행마다 stdout(.out)·stderr(.err)
├── events.jsonl      # ⑨ 관찰 기록 (덧붙이기만)
├── attachments/      # ⑧ 내용 해시 이름의 파일
├── registry/         # ⑤ 등록된 매니페스트 사본
(모듈 홈은 .taskforce 밖 — 등록한 모듈 디렉터리 자체. INTERFACE 2절)
```
- 상태는 SQLite 한 파일 — 블로커 해소·전이를 트랜잭션 하나로 묶어 엔진이 중간에 죽어도 반쯤 바뀐 티켓이 생기지 않게 한다.
- 이벤트 로그는 사람이 읽을 수 있는 JSONL — 보드·보고는 여기서 만든다.

### 5-1. 훅·구독 — 엔진 전체 사건을 바깥에 전달 (issue #38·#45)

대시보드·알림 같은 도구가 파일을 직접 읽지 않고도 **엔진 전체 작업**(티켓·실행·모듈·엔진)을 지켜볼 수 있게 두 길을 둔다.
엔진은 판단하지 않는다(T-0069) — "이런 일이 있었다"를 전달만 한다. 사건 종류는 DATA 3절.

| 길 | 누가 | 어떻게 |
|---|---|---|
| 훅 | 사람이 설정 | 사건이 남을 때 엔진이 명령·URL을 불러 준다(밀어 주기) |
| 구독 | 사람(`taskforce watch`) · Leader·AU(`tf subscribe`) · 대시보드 | 순번 `seq` 다음 사건을 받아 간다(끌어 가기). 끊겼다 다시 붙으면 마지막 순번부터 |

**훅**
```toml
# .taskforce/config.toml — 사람만 바꾼다(모듈은 못 바꿈)
[[hooks]]
on = ["ticket.created", "ticket.transition", "ticket.progress"]  # 관찰 기록 type 앞부분과 맞으면 부름("ticket"이면 ticket.* 전부, "*"이면 모든 사건)
command = ["./hooks/notify.sh"]   # 프로젝트 디렉터리에서 실행, 사건 JSON 한 줄을 stdin으로
# url = "http://127.0.0.1:8787/hook"   # command 대신 — 사건 JSON을 POST 본문으로
timeout = "5s"                    # 선택, 기본 5초
```
- 넘기는 것: 관찰 기록 한 줄(순번 `seq` 포함)에 **대상 요약**을 더한 것. 요약은 훅에만 싣고 `events.jsonl`에는 쓰지 않는다.
  body·result·실행 note 같은 내용은 싣지 않는다(DATA 3절과 같은 원칙).

  | 사건에 있으면 | 요약 |
  |---|---|
  | `ticket` | `ticket_info` — id·from·to·kind·status·progress·priority |
  | `run` | `run_info` — id·module·mode·status·exit_code·started_at·ended_at·handled·usage(사용량 요약) |
  | `module` | `module_info` — id·version·active·mode·paused·paused_by·paused_reason |
  | type이 `engine.` | `engine_info` — layer·restart_pending(예약된 재시작의 by·reason·at 또는 null) |
- **엔진을 막지 않는다**: 훅마다 따로 도는 스레드가 사건을 순서대로 부른다. 시간 제한을 넘기거나, 명령이 0이 아닌 코드로 끝나거나, URL이 4xx·5xx·연결 실패면 관찰 기록에 `hook.failed`(hook = 몇 번째 훅, event_type, ticket, reason)만 남기고 다음 사건으로 간다. 다시 보내지 않는다.
- **계속 실패하면 쉰다**: 같은 훅이 연속 5번 실패하면 60초 쉬고 `hook.paused`(failures·seconds·reason)를 남긴다. 쉬는 동안의 사건은 그 훅에 보내지 않는다(건너뜀).
  쉬고 나서 첫 사건을 보낼 때 `hook.resumed`(skipped = 건너뛴 수)를 남긴다. 또 연속으로 실패하면 쉬는 시간이 두 배씩(최대 1시간), 한 번이라도 성공하면 처음으로.
- 훅 하나에 1000건이 밀리면 새 사건은 버리고 `hook.failed`를 남긴다. `hook.*` 사건은 훅으로 보내지 않는다(실패가 끝없이 돌지 않게).

**구독**
- 순번: 사건마다 층 안에서 1씩 늘어나는 `seq`. 같은 층을 여는 다른 프로세스(`taskforce module pause` 등)와도 `events.jsonl` 파일 잠금으로 겹치지 않는다.
- `taskforce watch <project> [--on 접두어 …] [--since-seq N]` — 사건을 JSON 한 줄씩 계속 출력. `--since-seq`가 없으면 지금부터, 있으면 N 다음부터.
  엔진 서비스와 따로 떠도 된다(관찰 기록 파일을 순번으로 따라 읽는다). 요약(`*_info`)은 싣지 않는다 — 관찰 기록 그대로.
- API 연산 `subscribe`(since_seq · on · timeout ≤ 30초 · limit 기본 500): seq가 since_seq보다 큰 사건 중 on에 맞는 것을 돌려주고, 없으면 생길 때까지 기다린다(롱 폴링).
  돌려준 `seq`까지 받은 것이니 다음에는 그 값을 since_seq로 부른다. since_seq 없이 부르면 지금 위치만 돌려준다. 권한은 관찰 기록과 같다(Leader·AU·사람).
- 설정이 잘못되면(command·url 둘 다 있거나 없음, on이 비었음 등) 엔진이 뜰 때 이유와 함께 거절한다. 바꾼 설정은 엔진을 다시 띄우면 반영된다.
- 재시작: 엔진이 다시 뜨면 doing인데 실행이 없는 티켓을 todo로 돌린다(엔진 재시작은 모듈 실패로 세지 않는다).

## 6. 실행기 — 모듈을 깨우는 방법

| | oneshot | daemon |
|---|---|---|
| 깨우기 | `command`를 새 프로세스로 실행(작업 디렉터리 = 모듈 홈) | 떠 있는 프로세스에 "꺼낼 티켓 있음" 이벤트(API 롱폴링) |
| 죽음 판단 | 프로세스 종료 | 생존 신호 3번 끊김 |
| 정상 종료 | 잡은 티켓 중 아직 doing인 것은 내려놓음(todo) | — |
| 비정상 종료 | 잡은 티켓 실패 1회, 2회째 dropped + incident | 같음 |
| 종료 코드 75 | 잡은 티켓을 todo로(실패로 세지 않음) + 모듈 쉼(6-2절) | 같음 |

- 주입: `TF_ADDR · TF_TOKEN · TF_API · TF_HOME · TF_RUN · TF_NODE` + 매니페스트 `secrets`에 선언한 비밀(엔진 비밀 저장소에서).
- 노드 목록(issue #78, `taskforce/nodes.py`): 엔진은 뜰 때 `~/.config/taskforce/nodes.toml`에 자기 항목(노드 ID·경로·부모·pid·시작·생존 시각)을 올리고,
  하트비트마다 생존 시각만, 끝날 때 `state = "stopped"`. 부모 = 환경의 `TF_NODE`(없으면 init이 적은 `parent`, 그것도 없으면 루트).
  연결부(bridge)가 띄우는 안쪽 엔진도, 모듈이 직접 띄우는 엔진도 같은 길로 등록된다 — 연결부는 따로 하는 일이 없다.
  엔진은 자식을 추적하지 않는다. 목록 쓰기가 실패해도 엔진은 계속 돈다(`node.write_failed`).
- 실행 로그: stdout·stderr는 `.taskforce/runs/<실행 ID>.out|.err`. `taskforce logs <project> <R-…>`·API `logs`로 본다(그 실행의 모듈·Leader·AU·사람).

### 6-1. 실행 실패를 티켓에 남기기 (issue #46)

실행이 0이 아닌 코드로 끝나면(시간 제한·생존 신호 끊김으로 엔진이 끊은 경우 포함) 그 실행이 잡고 있던 **티켓마다** 진행 스레드에 `error` 항목을 붙인다.

```mermaid
sequenceDiagram
  participant M as 모듈(SDK)
  participant E as 엔진
  participant T as 티켓 스레드
  E->>T: system — /DV가 꺼냄, 실행 R-120 시작
  M->>T: note — 테스트 3개 실패, 원인 찾는 중
  M-->>E: 종료 코드 1 + 요약 {"failure":"quota","error":"…"}
  E->>T: error — 실행 R-120 실패 · 종료 코드 1 · 종류 quota · 메시지
  E->>T: system — 실패 1회째, 다시 todo
```

- **종류는 SDK가 정한다**: 실행 요약의 `failure`(quota·auth·network·stall·crash·other)를 그대로 옮긴다. 없으면 "알 수 없음" — 엔진은 판단하지 않는다(T-0069).
- **메시지**: 요약의 `error`, 없으면 stderr 끝부분. 최대 2000자. 엔진이 끊었으면 그 이유를 앞에 붙인다.
- 같은 값(failure·error 앞 200자)을 `run.ended` 사건에도 싣는다. 전문은 실행 로그에서.
- 다음 실행은 티켓의 `thread`에서 앞선 실패를 읽고 이어 간다(SDK가 프롬프트에 함께 준다).

### 6-2. 환경 실패는 쉬었다 다시 (issue #48)

사용량 한도·인증·네트워크 때문에 실패하면 모든 claude 모듈이 일과 상관없이 실패한다. 이걸 티켓 실패로 세면 대기 중인 티켓이 두 번씩 실패해 줄줄이 포기된다.
그래서 모듈(SDK)은 이런 실패를 **종료 코드 75**로 알리고, 엔진은 실패로 세지 않고 그 모듈을 잠시 쉬게 한다.

```mermaid
flowchart LR
  A[실행 종료] -->|0| B[정상 · 쉼 횟수 초기화]
  A -->|75| C[티켓 todo · 실패 횟수 그대로]
  C --> D["모듈 쉼: retry_after 또는 1분·2분·4분… 최대 tempfail_backoff_max"]
  D -->|시간 지남| E[module.backoff_ended · 다시 깨움]
  A -->|그 밖| F[실패 1회 · 2회째 dropped + incident]
```

- 쉼 상태는 tickets.db `meta`(`backoff:<모듈>`)에 둔다 — 엔진이 다시 떠도 이어진다.
- 쉬는 동안 디스패치는 그 모듈을 건너뛴다. 멈춤(pause)과 달리 시간이 지나면 저절로 풀린다.
- 쉬는 동안에도 사전 확인(`[gates]`)만은 돈다(issue #464, INTERFACE 7절): 디스패치가 `gate_queue`에서 티켓을 골라 **엔진이 먼저 쥐여 주고**
  `TF_GATE_ONLY=<티켓>`으로 띄운다. SDK는 그 티켓의 게이트만 돌리고 끝난다. Claude 세션 상한에는 들지 않는다.
  끝나면 `_end_gate`가 doing인 티켓을 todo로(`reason` = `gate only`, `started_at`은 되돌림) 돌리고, 쉼·`fail_count`·연속 실패는 건드리지 않는다.
  이번 쉼에 돌린 티켓은 `backoff:<모듈>`의 `gated`에 적는다. `run.started`에 `gate`(티켓)가 붙는다.
- 사건: `module.backoff`(module·attempt·seconds·until·failure·run), `module.backoff_ended`(module·attempt). 훅·`watch`로 사람에게 알릴 수 있다.
  - `module.backoff`: 모듈이 75로 끝나 쉬기 시작했다. `attempt`(몇 번째 쉼)는 **실패 종류(`failure`)와 상관없이** 75마다 1 오른다.
    `retry_after`가 있으면 쉬는 시간만 그 값이 된다 — 그래서 `busy`(30초)가 이어지면 `attempt`가 30초마다 오른다.
  - `module.backoff_ended`: 쉼 **한 번**이 끝나 다시 깨운다는 뜻일 뿐, **회복(문제가 풀림)이 아니다**. 깨운 실행이 또 75면 다음 `module.backoff`가 이어진다.
  - 회복은 따로 사건이 없다. 그 모듈의 `run.ended`가 정상(종료 코드 0)으로 끝나거나, 다음 `module.backoff`의 `attempt`가 다시 1인 것으로 안다.
- **쉼이 오래 이어지면 사람에게 한 번 알리기**(issue #500): 로그인 만료처럼 사람이 손대야 풀리는 실패는 쉼만 되풀이하고 아무도 모른다.
  엔진은 "얼마나 길면 알릴지"를 판단하지 않으니(T-0069) 훅으로 건다. 훅은 엔진 코드로 돌아서 claude가 막혀도 동작한다.
  `attempt`는 실행이 정상(0)으로 끝날 때만 처음으로 돌아가므로, "`attempt`가 N일 때만 알림"이면 이어진 쉼 한 번에 한 번만 알린다.
  "`attempt` N ≈ 몇 분"은 기본 쉼에서만 맞는다. `busy`는 사람이 손댈 일이 아니고 30초씩 쉬어 N에 금방 닿으니 건너뛴다.
  ```toml
  # .taskforce/config.toml
  [[hooks]]
  on = ["module.backoff"]
  command = ["python3", "hooks/backoff-alert.py"]
  ```
  ```python
  # hooks/backoff-alert.py — 같은 모듈이 N번째 이어서 쉬게 되면 한 번 알린다
  import json, subprocess, sys
  N = 6  # 기본 쉼(1·2·4·8·16분)이 끝난 뒤, 약 31분째. retry_after가 있으면 그 값만큼 쉬므로 시간은 달라진다
  ev = json.loads(sys.stdin.readline())
  if ev.get("failure") == "busy":  # 세션 자리가 다 참 — 사람이 손댈 일이 아니고 30초마다 attempt가 올라 헛알림이 난다
      sys.exit(0)
  if ev.get("attempt") == N:
      msg = f"{ev['module']} 모듈이 {N}번째 쉼 중(종류 {ev.get('failure')}) — 로그인·사용량을 확인하세요"
      subprocess.run(["osascript", "-e", f"display notification {json.dumps(msg, ensure_ascii=False)} with title \"taskforce\""])  # 메신저 웹훅 등으로 바꿔 쓴다
  ```
- SDK(`taskforce.sdk.agent_module`): 실패 종류가 `quota`·`auth`·`network`·`busy`(기기 전체 Claude 세션이 다 참, issue #247)면 75, `stall`·`crash`·`other`면 1. claude 한도 메시지에 풀리는 시각(`…limit reached|<epoch>`, `resets 10:30am (Asia/Seoul)`)이 있으면 `retry_after`로 싣는다.
  한도는 계정 단위라 SDK가 그 시각을 사용자 단위 공용 파일(`~/.cache/taskforce/claude-quota.json`, `TASKFORCE_CLAUDE_QUOTA`로 바꿈)에 남기고,
  같은 계정의 다른 모듈·인스턴스는 그 시각 전에는 claude를 띄우지 않고 바로 `quota`·`retry_after`로 끝낸다(issue #149). 엔진은 바뀌지 않는다.
- 동시 실행: 모듈당 기본 1(매니페스트로 늘림), 상한은 D12(issue #247).
  - 칸 나누기: 빈 칸마다 모든 모듈의 다음 티켓(블로커 없음) 중 우선순위(에이징 반영) → 오래 기다린 순으로 골라 그 모듈을 띄운다. 모듈 이름 순서는 상관없다.
  - Claude 세션 상한: claude를 띄우는 모듈(`taskforce.sdk.agent_module` + agent.toml `backend` = claude)만 센다. 이 기기의 모든 tf 인스턴스가 상한 하나(기본 10)를 나눠 쓴다.
    SDK `run_agent`는 claude를 띄우기 전에 `~/.cache/taskforce/claude-slots/<i>.lock` 하나를 flock으로 잡고(잡은 pid를 적음), 끝나면 놓는다. 프로세스가 죽으면 잠금이 저절로 풀린다.
    엔진은 띄우기 전에 다른 프로세스가 잡은 슬롯과 자기 claude 실행 수를 빼고, 남은 만큼만 띄운다.
    인스턴스끼리 거의 동시에 노려 슬롯이 없으면 SDK가 `busy` + `retry_after` 30초로 75를 낸다. 티켓은 실패로 세지 않고 todo로 돌아간다.
    상한은 슬롯 폴더의 `config.toml`에 `max = N`으로 사람이 바꾼다(폴더는 `TASKFORCE_CLAUDE_SLOTS`로 바꿈). 세션 안의 서브에이전트·tf 밖의 claude는 세지 않는다.
  - 엔진 설정 `max_concurrency`(기본 20)는 이제 폭주를 막는 층 전체 프로세스 안전 상한이다.
    **옮기기**: 옛 설정 `max_concurrency = 4`가 남아 있으면 그 4가 Claude 상한보다 먼저 걸린다. 줄을 지우거나 20 이상으로 올린다.
    `tf await` 명령은 실행 자리를 쓰지 않는다 — 같은 값을 await끼리의 상한으로 따로 센다(함께 뜨는 프로세스는 최대 두 배, issue #462).
- 도는 `tf await`(doing)를 `cancel`하면 주인인 엔진이 명령의 프로세스 그룹을 끝내고 `cancelled`로 닫는다. 엔진이 다시 떠도 다시 시작하지 않는다(issue #462).
- `timeout`을 선언한 모듈만 시간 초과로 끊는다(4-1절).

## 7. 사람 창구 — 층 0의 "바깥"

사람은 층 0의 바깥이다(T-0057). 엔진 입장에서 사람은 **최상위 연결부의 반대편**이다.

- 층 0의 `@up`·`@up:AU` 티켓 → 사람 inbox(결정 보드)로 나간다.
- 사람이 답하면 그 티켓이 done되고 → 기다리던 층 0 티켓의 블로커가 풀린다.
- 사람이 새로 주는 것(`directive`) → 층 0 Leader inbox로 들어온다.
- 1단계 창구: CLI + 티켓 대시보드(issue #39 — 처음의 HTML 결정 보드 T-0010을 대신함). 대시보드에서 보고, 답하고, 지시하고, 모듈을 멈추고 켠다. Discord는 1단계 말미 이후.
- 엔진의 몫은 `@up` 티켓을 사람 inbox에 두는 데까지다. 대시보드(`taskforce dashboard`)는 사람이 필요할 때 띄우는 tf의 도구이고, 하트비트가 띄우지 않는다(OPERATIONS D10, 엔진 #20 닫음). 기본은 127.0.0.1에만 열고, 처리는 사람(`@outer`) 이름으로 엔진 규칙을 그대로 거친다.
- 바깥(휴대폰)에서 쓸 때는 대시보드 허브(`taskforce hub`, issue #49)를 앞에 둔다. 허브는 로그인·인스턴스 목록·전달만 하고 DB를 열지 않는다(인스턴스마다 tf 버전이 다를 수 있어서). 허브를 거친 처리는 스레드·관찰 기록(`human.via_hub`)에 "허브 경유"로 남는다.
- 다른 프로그램(예: 자기 웹 서버를 가진 앱)은 대시보드 없이 `taskforce ticket|module <동작> <인스턴스> …` 명령만으로 사람 창구를 다 쓸 수 있다(issue #79): `board`·`summary`는 대시보드 API와 같은 JSON, 결과는 언제나 JSON, 실패는 종료 코드 1과 stderr의 `{"error": …}`. `--via <이름> --user <누구>`를 주면 허브와 같은 방식으로 "<이름> 경유"가 남는다.
  모듈 하나를 보여 줄 때는 `module <ID>`(홈·실행 설정·받는 종류별 backend·모델·SDK가 실행 때 만드는 시스템 프롬프트 전문 · `model_choices` = `set-model`로 고를 값: claude면 `""`(기본)·`opus`·`sonnet`·`haiku`, 엔진이 목록을 모르는 backend면 `choices` null — issue #391. `model_choices.backends` = backend마다 `models`(모델마다 `efforts` 단계, null = effort 없음 · 모델 목록을 모르면 `models` null) · `efforts`(목록에 없는 모델 이름의 단계) · `error`(그 backend로 못 도는 이유 — 설정이 안 맞거나 CLI가 없음, 로그인은 보지 않음) — issue #432), 바꿀 때는 `set-model <ID> [<모델|"">] [--backend B] [--effort E]`(agent.toml 맨 위 `backend`·`model`·`effort`만 고치고 다음 실행부터 적용, 관찰 기록 `module.model_set`)를 쓴다(issue #382). backend가 바뀌면 따로 주지 않은 model·effort는 그 backend 기본으로 돌아가고, 결과 `after`에 바뀐 뒤 값이 있다. 층의 SDK 에이전트 모듈 전부를 바꿀 때는 `set-all [--backend B] [--model M] [--effort E] [--dry-run]`(모듈마다 같은 변경 — 하나라도 거절되면 아무것도 안 바꿈. 결과 `changed`(전·후)·`unchanged`·`skipped`(스크립트 모듈)·`kept_by_kind`(종류별로 따로 적혀 남는 값), `--dry-run`은 바꾸지 않고 같은 결과만 — issue #432). effort는 claude(`--effort`)·codex(`-c model_reasoning_effort`)만 받는다. 사람 창구가 남의 홈 파일을 직접 고치지 않게 하려는 것이다.

## 8. 검사 순서 — 티켓 하나가 들어올 때

```
토큰 → (보낸 주소, 실행) 확인
  → 받는 주소가 있나 / 도달 규칙(@up은 Leader만, @up:AU는 AU만, 다른 층 주소 불가)
  → 받는 모듈이 그 kind를 선언했나 → body가 스키마에 맞나
  → 저장(트랜잭션) → blocks가 있으면 그 티켓에 블로커 등록 → 관찰 기록
```
- 하나라도 어기면 보내는 순간 거절하고 이유를 돌려준다(보낸 쪽이 바로 안다).

## 9. 연결부 — 안쪽 엔진과 바깥 엔진 잇기

- 안쪽 엔진은 바깥에서 받은 **모듈 토큰**으로 바깥 API를 부른다. 바깥 엔진은 안쪽이 있는지 모른다.
- 아래로: 바깥 T가 M3 inbox에 오면 안쪽 Leader inbox에 거울 T′를 만든다. T′의 상태를 T에 그대로 반영한다.
- 위로: 안쪽 `escalate`는 안쪽 거울 U + 바깥 decision D. D가 끝나면 U가 끝난다.
- 생존: 안쪽 하트비트가 돌 때마다 바깥에 생존 신호. 끊기면 바깥 규칙대로.
- 사람 창구(7절)는 연결부와 같은 모양 — 반대편이 엔진이 아니라 사람일 뿐이다.
- 규칙(엔진 #21·#54): 연결부가 바깥에 이 모듈(M3) 이름으로 `rules`를 불러, 쌓인 것 중 `inheritable`(바깥 층 규칙 + M3의 R&R 등록본 + M3의 `RULES.md`)을
  안쪽 `.taskforce/rules.inherited.md`로, `goals`(M3의 `GOALS.md`)를 안쪽 `.taskforce/goals.inherited.md`로 내려 준다(10초 간격, 바뀔 때만).
  안쪽 `rules`는 이어받은 것 → 안쪽 층 규칙 → 안쪽 모듈의 R&R → 규칙 → 목표 순서로 쌓는다(안쪽 Leader는 자기 `GOALS.md`가 없으면 이어받은 목표).
  옛 바깥 엔진(`inheritable` 없음)이면 `text` 전체를 이어받는다(INTERFACE 2-2절).

### 9-1. 역할 — 계약만 고정하고, 자리는 채우거나 비운다 (issue #331)

역할(`config.toml`의 `leader`·`auditor`·`registrar`)은 **권한을 가진 주소**일 뿐이다. 엔진은 그 자리의 모듈이 LLM인지 스크립트인지 모른다.
계약(받는 것·내놓는 것)만 지키면 무엇으로 채워도 되고, `""`로 비워도 층은 돈다.

| 역할 | 계약 | 비었을 때(`""`) |
|---|---|---|
| Leader | 바깥 티켓을 받아 나누고, 위(`@up`)로 올린다 · 엔진 알림(incident·업그레이드)을 받는다 | 바깥이 받을 모듈에 바로 보낸다 · `@up`이 없다(실패는 맡긴 쪽에 결과로 돌아간다) · 엔진 알림은 관찰 기록에만 |
| 감사(AU) | 끝난 티켓·기록을 보고 문제 티켓을 낸다 · `@up:AU` | 엔진의 기본 검사와 관찰 기록만 남는다 |
| 등록 담당(DV) | 승인된 설치·계약·R&R 반영 · 재시작·업그레이드 | 바깥(`@outer`)만 한다 |
| 지식 저장소(ST, `librarian`) | 물음에 답하려고 층의 모든 티켓을 `get`으로 읽는다(쓰기·관찰 기록·첨부는 아님, issue #559) | ST도 다른 모듈처럼 자기가 주고받은 티켓과 `refs`로 받은 티켓만 읽는다 |

`taskforce init <project> --profile full|worker`로 고른다(이미 있는 `config.toml`은 바꾸지 않는다).
- `full` — 역할 셋을 둔다(지금까지와 같다). 부모가 없는 층의 기본값.
- `worker` — 역할을 모두 비운다. 스크립트 모듈(`taskforce.sdk.script_module`)만 도는 층. 부모가 있는 층(`TF_NODE`)의 기본값.
- 연결부(9절)가 만드는 안쪽 층은 안쪽 Leader가 바깥 티켓을 받는 구성이라 `full`로 만든다.
- 섞는 조합(예: LLM Leader + 스크립트 감사)은 프로필 없이 `config.toml`의 역할 줄을 고친다. 프리셋·`role add`·역할 구현 체인은 실제로 섞은 층이 생기면 만든다.

예 — LLM 모듈 안에 빌드 워커를 두기(새 구조 없이 연결부로): 바깥에서는 그냥 `/DV`다. 안쪽 층 = Leader(DV의 LLM, 지금 DV가 하던 판단) + Builder(스크립트 모듈).
안쪽 Leader가 Builder에 빌드 티켓을 보내고 블로커로 쉰다. Builder의 실패는 안쪽 Leader에게 결과로 돌아오고, 바깥으로는 안쪽 Leader가 스스로 올리기로 한 것만 간다.
그 자리에서 실행 / `tf await` / 모듈 안 안쪽 층 / 층 스크립트 모듈 중 무엇을 고를지는 issue #330의 가이드를 따른다.

## 10. 구현 언어와 범위

- **Python**(표준 라이브러리 중심 + SQLite). 엔진은 판단이 없는 작은 코드라 성능보다 고치기 쉬움이 중요하고, 시제품(`ticket.py`)과 이어진다.
- 1단계에서 하지 않는 것: 네트워크 차단·샌드박스(T-0046 검토에서 뺌), 여러 기계에 나눠 돌리기, 사용량 제한(T-0061).

## 11. 열린 점

- 박자 간격·에이징 간격·동시 실행 상한 기본값 — D12.
- 데이터 스키마(티켓 테이블·이벤트 형식) 세부 — D4.
- 사람 창구 화면·Discord 연동 — D10.
