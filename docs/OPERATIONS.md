# D2 · D7 · D8 · D9 · D10 · D11 · D12 — 운영 설계

> 확정된 인터페이스(T-0046)·코어 모듈(T-0084)·엔진(T-0087)·데이터(D4)에서 따라 나오는 운영 세부를 한곳에 정리한다.
> 새 원칙은 만들지 않는다 — 위 결정의 적용이라 **Leader 직접 결정**(위임 T-0045, 번복 가능)으로 확정하고 결정 보드에 남긴다.
> 공유본: `docs/html/operations.html`

## D2. 운영 모델 — 일이 도는 방식 (요약)

| 무엇 | 규칙 | 근거 |
|---|---|---|
| 일의 단위 | 모든 일은 티켓. 종류는 받는 모듈이 선언 | INTERFACE 3절 |
| 큐 | 주소 하나에 inbox(남이 보낸 것) · backlog(`@self`·`@timer`) · 내부 큐(모듈 자유) | INTERFACE 1절 |
| 꺼내는 순서 | 블로커 남은 티켓은 건너뜀 → 우선순위 → 이미 시작한 일 → inbox → backlog → 오래된 것 | INTERFACE 3-1 |
| 남에게 맡기기 | 별도 티켓을 만들어 던지고 내 티켓의 블로커로 건다. 결과는 내 티켓 log로 | INTERFACE 3-1 |
| 시간 | 엔진은 "죽었나"만, "늦었나"는 deadline을 보고 기다리는 쪽이 | INTERFACE 4-1 |
| 낡은 티켓 | 보낸 쪽·주인·Leader가 pause·edit·resume·cancel·supersede, refs로 전제 변경 알림 | INTERFACE 4-2 |
| 분배·결정 | Leader가 지시를 쪼개 배정, 위임 범위 밖은 `@up` | MODULES 1절, T-0045 |
| 정기 보고 | Leader가 매일 층 전체 보고(`report`, 직접 결정 목록 포함) → `@up` | MODULES 1절 |
| 회고 | 각 모듈 리더가 timer로 회고 → 자기 개선점은 `improve`로 자기 backlog | MODULES 0-2 |
| 사람의 결정 | 최상위 `@up`의 `decision` 티켓 — 사람은 층 0의 바깥 | T-0057 |

## D7. 모듈 SDK (선택) — 모듈을 쉽게 만드는 도구

엔진과 별개로, 모듈이 골라 쓰는 라이브러리·템플릿. 쓰지 않아도 인터페이스만 지키면 모듈이다.

| 구성 | 내용 |
|---|---|
| **`tf` 클라이언트** | 티켓 API 호출(Python 패키지 + CLI). `TF_*` 환경변수를 읽어 자동 설정 |
| **headless claude 러너** | 이크란 방식: `claude -p --output-format stream-json --input-format stream-json --permission-mode acceptEdits --append-system-prompt <역할 프롬프트>`. 구독 인증을 위해 `CLAUDE*`·`ANTHROPIC*` 환경변수를 지우고, 작업 디렉터리는 모듈 홈. **멈춤 감지**(출력이 N분 없으면 끊음), **사용량 수집**(실행 요약 `usage`에 기록, T-0061) |
| **모듈 홈 템플릿** | `CHARTER.md`(R&R — 등록본, 모듈이 못 고침) · `RULES.md`(모듈 규칙) · `GOALS.md`(목표) · `MODULE.md`(플레이북) · `playbooks/` · `schemas/<kind>.json` · `module.toml` · `notes/`(운영 노트) — INTERFACE 2-2절 |
| **리더 템플릿** | 꺼내기 → 직접 처리 또는 내부 워커에 분배 → 블로커 걸기 → 완료 보고. 회고 timer → `improve` |
| **변경 관리 관례** | 홈을 git으로 관리하고, 자동 커밋 / 사람 승인 2단(T-0020)을 모듈이 골라 씀 |
| **안쪽 층 키트** | 모듈 안에서 같은 엔진을 띄우는 설정 + 연결부 |
| 다른 백엔드 | `agent.toml`의 `backend`(`claude` 기본 · `grok` · `codex` · `opencode` · `kimi`)로 러너를 고르고, `[backends]`(예: `report = "kimi"`)로 받는 종류마다 바꾼다(issue #236·#237·#320). 러너마다 `sdk/<이름>.py` 하나가 `run_agent`와 같은 모양이다. codex·kimi·grok은 agentport(ACP로 에이전트를 부르는 필수 의존 패키지)를 거쳐 격리 홈 `~/.agentport/<에이전트>`에서 돌고, 실패 분류도 agentport 것을 그대로 쓴다(issue #443). 홈 `skills/`는 claude 밖 백엔드 모두 시스템 프롬프트 끝의 스킬 목록으로 읽는다. `allowed_tools`는 claude·opencode(`permission`으로 옮김)만 — 다른 백엔드에 있으면 시작 전 실패. 주면 기본 목록(`tf` + 파일 도구)을 **대체**한다(더하지 않는다). claude에선 목록에 `Read`와 `Bash(…)`가 함께 있으면 읽기 전용 명령(`ls`·`wc`·`head`·`tail`·`cat`)을 늘 더한다(issue #418). `tools`는 claude만 쓴다. `model`은 `backend`의 모델, 다른 backend인 종류는 `[models]`나 CLI 기본. `effort`(생각 깊이, issue #432)도 `backend`의 실행에만 넘기고 claude·codex만 받는다. 실행 요약에 `backend`가 남고 사용량 보고(`usage_report`)의 `total.backends`가 CLI별 합을 보인다. 공용 한도·사용량 파일은 claude 전용. codex는 ChatGPT 구독 로그인, kimi는 `kimi login`, opencode는 쓰는 모델 회사의 API 키를 `[run] secrets`로 받는다. grok·codex·opencode·kimi 모두 실측 전 |

## D8. 첨부 · 모듈 홈

- **모듈 홈 = 모듈 디렉터리**. 팩(원본 틀)을 `taskforce install`(또는 승인 후 DV의 `install`)로 `.taskforce/homes/<ID>/`에 복사해 만든다. 매니페스트·코드·역할·노트·작업 파일·안쪽 층(`inner/`)이 한곳에 있고, 홈 전체는 프로젝트 버전 관리 밖이지만(T-0094), 인스턴스 레포가 있으면 엔진이 설정 영역(역할·규칙·목표·프롬프트·매니페스트·`agent.toml`·`skills/`·`tools/`·`scripts/`·`schemas/`·`knowledge/`, 층 `config.toml`·`rules.md`)을 실행 끝·5분 주기·업그레이드 직전에 자동 커밋한다(issue #403, 자세히는 INTERFACE). 내부(`run`·`timers`)는 모듈이 스스로 바꾸고, 계약은 추가=Leader 승인·빼기·변경·secrets=사람 승인 후 DV가 반영. 스스로 코드를 못 고치는 스크립트 모듈은 DV가 승인을 근거로 `tf install --upgrade <팩> --approval <티켓>`으로 팩의 코드를 홈에 넣는다(issue #26 — 코드만이면 Leader 승인, 계약이 바뀌면 위 규칙. 팩에 있는 파일만 덮어쓰고 상태·노트는 남김. daemon은 다시 켜질 때 반영). **R&R(`CHARTER.md`)은 계약처럼 등록본을 쓴다**(issue #54) — 그 층 Leader가 승인(`body.module`·`body.charter`, Leader 자신은 사람)하면 DV가 `tf update-charter <모듈> --approval <티켓>`으로 반영하고, Leader는 사건 `module.charter_updated`를 사람 보고에 넣는다. `CHARTER.md` 없이 설치된 모듈의 첫 등록도 같은 길(또는 팩에 넣고 `install --upgrade`). 규칙(`RULES.md`)·목표(`GOALS.md`)는 모듈이 직접 고치고 바뀌면 `module.rules_changed`·`module.goals_changed`가 남는다. 다른 모듈 홈은 읽지도 쓰지도 않는다(1단계는 약속, 샌드박스는 나중).
- **첨부**: 티켓 API로 올리면 내용 해시로 저장(변경 불가). 그 첨부가 실린 티켓의 보낸 쪽·받는 쪽만 읽을 수 있고, 블로커 해소로 결과가 복사되면 기다리던 티켓 주인도 읽는다.
- **보존**: D12.

## D9. 자가개선 — 세 루프 + 성장

| 루프 | 입력 | 판단 | 산출 | 승인 |
|---|---|---|---|---|
| ① 모듈 내부 | 리더 회고 timer · 받은 `improve` | 그 모듈 리더 | 플레이북·프롬프트·내부 구조 변경 | 모듈 스스로 |
| ② 지식 | LN `learn` timer · `signal`(완료 결과·사람 피드백·회고) | LN | 상위 지식·원칙 개정 제안(`decision`) | 상위 지식은 Leader, 원칙은 사람 |
| ③ 구조 | AU `audit` timer · `audit-request` · 관찰 기록 | AU | 제거·병합 제안(`decision`) | 사람(구조 변경) |
| 성장 | 누구든 `design-request` | AR | 새 모듈·기능 설계 | 사람 → DV 구축·등록 |

**지표**(관찰 기록에서 엔진 밖 도구가 계산, AU·LN이 읽음): 티켓 처리 시간 · 블로커 대기 시간 · drop 비율 · incident 수 · 기한 초과 수 · **사람 번복 비율**(Leader 직접 결정이 뒤집힌 비율 — 위임 범위 조정의 근거).

## D10. 사람 창구

사람은 층 0의 바깥이고, 흐름은 둘뿐이다(T-0062).

| 흐름 | 1단계 방식 |
|---|---|
| 사람 → 시스템: 지시·질문·피드백 | `tf send /Leader directive "…"`(사람 신원으로) — 피드백은 `refs`로 원 결과를 가리킴 |
| 시스템 → 사람: 결정 요청 | 최상위 `@up`의 `decision` → **결정 보드 HTML**(공유 링크). 답은 보드의 "답변 모아 복사" → 대화·CLI로 넣으면 그 티켓이 done되고 기다리던 블로커가 풀림 |
| 시스템 → 사람: 보고 | Leader의 매일 `report` → HTML 보고서(공유 링크) |
| 내가 맡긴 일의 결과 | 내가 보낸 `directive` 티켓의 done 결과 — 보드에 함께 표시 |

- Discord(이크란 연동)는 1단계 말미 이후(T-0010) — 같은 두 흐름을 버튼·스레드로 옮기는 것뿐이다.
- **플랫폼·엔진의 몫은 `@up`으로 사람 inbox에 올리는 데까지다**(사람 결정, 2026-10-28 — T-000026의 "엔진 자동 렌더" 부분 번복, 엔진 #20 닫음).
  보드·시각화는 사람이 티켓 CLI(`taskforce ticket …`) 위에서 쓰는 **사람 쪽 도구**다 — 엔진이 보드를 자동으로 만들거나 공유하지 않고, 사람 창구 모듈도 두지 않는다.

## D11. 확장 · 셀프 호스팅

- **프로젝트 = 층 0 하나**: `projects/<이름>/`에 자기 `.taskforce/`(티켓·홈·기록)를 두고 `taskforce run --project projects/<이름>`으로 띄운다. 프로젝트마다 Leader·AU 등 코어 모듈을 **같은 프로그램으로 따로 등록**한다. 사람은 각 프로젝트 층 0의 바깥이다.
- **모듈 팩**: `taskforce/packs/<ID>/` 디렉터리 하나(tf 패키지에 함께 설치됨, 이름만으로 설치 가능) = 모듈의 원본 틀(`module.toml` + `CHARTER.md` + `RULES.md` + `GOALS.md` + `MODULE.md` + 코드 + `schemas/`). 팩은 배포물이라 버전 관리되고, 프로젝트는 팩을 골라 **설치**한다(홈으로 복사) — 설치는 생애주기(D13)대로 사람 승인. 설치 뒤의 변화는 홈 안에만 있다.
- **플랫폼 = 프로젝트 #0 = tftf**: tf를 개선하기 위한 tf 인스턴스를 `~/workspace/tftf`에 띄운다(2026-10-28 분리 — tf 실행본은 그 안의 클론, main만). 모듈 추가·개선·문서는 자기 티켓으로 처리하고, 엔진 문제는 `taskforce-engine` issue로 올리고 DV가 PR·자동 머지로 처리한다(T-0101 — 5분 감시 모듈이 넘김).
- biz-wiz는 2단계 **프로젝트 #1** — 1단계 완료 후 시작.

## D12. 운영 정책 — 기본값

| 항목 | 기본값 | 바꾸는 곳 |
|---|---|---|
| 하트비트 박자 | 30초 | 엔진 설정 |
| 에이징 | 가동 시간 24시간 대기마다 한 단계(최대 P1) | 엔진 설정 |
| 알림(`--fyi`) 묶어 깨우기 | 알림만 쌓였으면 가장 오래된 것이 6시간 기다렸을 때 한 번 깨워 모두 넘김 — issue #258 | 엔진 설정 `fyi_wait` |
| 생존 신호 | 60초마다, 3번 끊기면 죽음 | 엔진 설정 |
| 실패 | 실행 실패 2회째 dropped + incident | 고정(인터페이스) |
| 환경 실패(종료 코드 75) | 실패로 세지 않음. 모듈을 1분부터 두 배씩, 최대 30분 쉼(`retry_after`가 있으면 그 값) — issue #48 | 엔진 설정 `tempfail_backoff_max` |
| 동시 실행 | 모듈당 1. Claude 세션은 이 기기의 모든 tf 인스턴스를 합쳐 10개(스크립트 모듈·다른 백엔드는 안 셈). 층 전체 프로세스 안전 상한 20 — issue #247 | 매니페스트 `[run] concurrency`(daemon은 1만) · 기기 공용 `~/.cache/taskforce/claude-slots/config.toml`의 `max`(사람) · 엔진 설정 `max_concurrency` |
| 정기 일정 | Leader 보고 매일 09:00 · sweep 매일 · AU 12시간 · ST compact 7일 · LN 12시간 | 각 매니페스트 |
| 보존 | 관찰 기록 90일 · 닫힌 티켓의 첨부 30일 후 정리(참조가 남아 있으면 유지) | 엔진 설정 |
| 비밀 | `.taskforce/secrets`(권한 0600, git 제외)에 저장 → 선언한 모듈 실행에만 환경변수로. 로그·티켓·첨부에 쓰지 않음 | 사람 |
| 백업 | `tickets.db`를 매일 사본 | 엔진 설정 |
| 훅 | 없음. `[[hooks]]`로 엔진 사건을 바깥 명령·URL에 전달(`on = ["*"]`이면 전부, 시간 제한 기본 5초, 실패는 `hook.failed`만, 연속 5번 실패면 60초부터 쉬고 `hook.paused`) — ENGINE 5-1절 | 사람(엔진 설정) |
| 구독 | 설정 없음. 사람은 `taskforce watch <project> [--on 접두어…] [--since-seq N]`, Leader·AU는 `tf subscribe` — 순번 `seq`로 이어 받기(ENGINE 5-1절) | — |
| 사용량 | 1단계는 수집만(T-0061) | — |
