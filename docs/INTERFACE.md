# D6 모듈 인터페이스 명세 — `taskforce/1` (확정, T-0046)

> 플랫폼 ↔ 모듈, 그리고 모듈 ↔ 모듈 사이의 **유일한 계약**. 모든 층(재귀)에서 같은 명세를 쓴다.
> 근거 결정: T-0032(모듈=블랙박스) · T-0034(격리·변경 관리는 모듈 내부) · T-0038/T-0041(Leader) · T-0043(재귀·큐·timer tick)
> 공유본: `docs/html/interface.html`

## 0. 원칙

1. **한 인터페이스, 모든 층** — 바깥 층은 모듈을 블랙박스로 본다. 모듈은 자기 홈 안에서 같은 플랫폼(런타임)을 다시 띄워 하위 모듈을 둘 수 있다.
2. **면적 최소** — 주소 · 매니페스트 · 티켓 봉투 · 티켓 API · 기본 서비스(큐·timer·첨부·디렉터리) · 실행 규약. 이 밖은 없다.
3. **플랫폼은 판단하지 않는다** — 봉투 검사 · 상태 전이 · 전달 · 실행만. 내용(body·data)의 의미는 받는 모듈이 해석한다.
   (이 문서에서 **플랫폼 = 엔진**, 즉 버스·런타임·하트비트·연결부를 이루는 코드다. Leader·AU 같은 코어 모듈은 LLM을 쓰더라도 플랫폼이 아니라 **모듈**이다 — 판단은 전부 모듈에 있다.)
4. **실패에 강하다, 시간은 판단하지 않는다** — 꺼낸 티켓은 그 실행에 묶이고, 실행이 죽으면 자동으로 큐로 돌아온다. "이 일이 너무 오래 걸리나"는 고정값으로 정하지 않는다 — 보낸 쪽이 원하면 `deadline`을 주고, 넘겼을 때 어떻게 할지는 기다리는 쪽이 판단한다(4-1).
5. **전송 방식 중립** — 연산은 추상으로 정의한다. CLI·HTTP·stdin JSON 바인딩은 참고 구현.

---

## 1. 주소와 도달 범위

- **주소**는 층을 따라 내려가는 경로: `/Leader`, `/AU`, `/M3`, 층 1 안에서는 `/M3` 내부 런타임이 `/a`, `/b`를 가진다(바깥에서는 안 보임).
- 모듈은 **자기 층만** 본다. 하위 층 주소는 바깥에 노출되지 않는다.

| 받는 곳 | 누가 보낼 수 있나 | 설명 |
|---|---|---|
| 같은 층 모듈 `/<ID>` | 그 층의 모든 모듈 | 일반 업무 티켓 |
| `@up` | 그 층의 Leader만 | **바깥으로 올리기** — 바깥 층에서는 "이 모듈이 바깥 Leader에게 보낸 티켓"으로 보인다. **최상위 층이면 사람에게** 간다 |
| `@up:AU` | 그 층의 AU만 (T-0047) | 그 층 Leader에 관한 감사 의견을 Leader를 거치지 않고 **바깥 AU**로 직통. **최상위 층이면 사람에게** 간다 |
| `@self` | 자기 자신 | backlog에 자기 일 넣기 |
| `@peer:<인스턴스>` | 최상위 층의 Leader만, `directive`만 | **같은 기계의 다른 tf 인스턴스 Leader에 지시를 바로 넘긴다.** 보낼 수 있는 인스턴스는 보내는 쪽 설정 `peers`에 적힌 것뿐이다. 받는 쪽에는 바깥(`@outer`)이 보낸 directive로 들어가고, 스레드에 보낸 인스턴스·모듈·티켓이 남는다. 보내고 끝이다 — 결과를 블로커로 기다리지 않는다. 받는 엔진이 꺼져 있어도 들어가고 켜지면 처리된다(issue #505) |

- **사람은 별도 주소가 없다(T-0057).** 최상위 층(층 0)의 바깥이 곧 사람이다 — 최상위 Leader의 `@up`과 최상위 AU의 `@up:AU`가 사람에게 간다. 어느 층의 어떤 모듈도 사람을 직접 부를 수 없고, 사람에게 닿는 길은 층마다 `@up`을 타고 올라가는 것뿐이다. 사람이 층 0에 일을 줄 때도 바깥 티켓이 들어오듯 층 0 Leader inbox로 들어온다 — 사람은 층 0을 품은 "바깥 층"과 같다.
  - 사람과 시스템 사이 흐름은 **둘뿐**이다(T-0062): ① 사람이 만든 티켓 → 안에서 처리 → 결과 전달(그 티켓의 done) ② 안에서 생긴 일 → 최상위 `@up`으로 보고·결정 요청.
  - **피드백도 ①이다** — 사람이 최상위 Leader에게 새 티켓을 만들고 `refs`로 원 결과를 가리킨다. 별도 평가 기능·전용 종류는 없다. Leader가 해당 모듈로 보내거나 LN에 학습 신호로 넘긴다.
- **주소 = 우편함 이름.** 주소 하나에 큐가 달린다 — 남이 보낸 것은 **inbox**, 자기(`@self`)·timer(`@timer`)가 넣은 것은 **backlog**. 모듈이 만드는 내부 큐도 이 주소 아래에 붙는다.
- 실행 시 받는 `TF_ADDR`은 "이번 실행이 어느 우편함의 주인인가"를 알려준다. 같은 프로그램이 다른 층·다른 이름으로 설치될 수 있으므로 모듈은 자기 이름을 하드코딩하지 않는다.
- 바깥에서 모듈 주소로 온 티켓은 그 모듈의 inbox에 들어간다. 모듈이 안에 런타임을 띄웠다면, 그 inbox는 **안쪽 층 Leader의 inbox**로 연결된다.

## 2. 매니페스트 `module.toml`

```toml
interface = "taskforce/1"
id        = "M3"
version   = "0.1.0"
summary   = "페인 카드를 돈 흐름 가설로 바꾼다"      # 디렉터리에 보이는 한 줄

[run]
command   = ["./bin/run"]          # 플랫폼이 실행하는 진입점(홈 기준 상대 경로)
mode      = "oneshot"              # oneshot(깨울 때마다 실행) | daemon(상주, 이벤트 대기)
timeout   = "2h"                   # (선택) 한 번 실행의 안전 상한 — 모듈이 자기 일에 맞게 정함, 없으면 무제한
secrets   = []                     # 필요한 비밀의 이름만. 값은 실행 시 환경변수로 주입

[[accepts]]                        # 받는 종류(kind) — 이름·형식은 받는 모듈이 정한다
kind      = "pain"
schema    = "schemas/pain.json"    # data 검증(JSON Schema)

[[accepts]]
kind      = "variant-request"
schema    = "schemas/variant-request.json"

[[timers]]                         # 정기 일정 — 때가 되면 @timer 티켓이 내 backlog에 (여기서만 선언)
name      = "retro"
every     = "1d"                   # 또는 cron = "0 9 * * MON"
```

| 항목 | 왜 있나 |
|---|---|
| `interface` · `id` · `version` · `summary` | 계약 버전 · 주소 · 모듈 버전 · 디렉터리에 보이는 한 줄 |
| `prefix` (선택) | 이 모듈이 받는 티켓 번호의 접두어(예: `AU` → `AU-123`). 영문 대문자·숫자 2~8자, 없으면 모듈 ID 대문자. 내부 항목(issue #36) |
| `run.command` · `run.mode` | 무엇을 어떻게 실행하나. mode에 따라 "죽었나" 판단이 프로세스 종료(oneshot) / 생존 신호(daemon)로 갈린다 |
| `run.timeout` (선택) | 출력 없이 멈춘 실행이 자리를 영원히 차지하지 않게 하는 모듈 자신의 안전 상한 |
| `run.secrets` | 비밀 값이 홈·레포·티켓·로그에 남지 않게 — 이름만 선언, 값은 실행 시 주입. 누가 무엇을 쓰는지도 드러난다 |
| `[[accepts]]` | ① 보낼 때 즉시 검사(틀린 종류·형식은 보내는 순간 거절) ② 디렉터리 공개 ③ 종류별 계약·버전 단위. **없으면 아무도 이 모듈에 일을 못 보낸다** |
| `[[timers]]` | 회고·보고·감사 같은 주기적인 자기 일. 매니페스트에만 두어 재시작에도 유지되고 감사에 보인다 |

- **뺀 것**(T-0046 검토, 2026-10-27): `emits`(플랫폼이 안 쓰고 관찰 기록과 중복) · `needs.network`(블랙박스 네트워크 차단은 구현 비용이 커서 1단계 제외, 필요하면 추가) · `timer.subscribe()` API(매니페스트 선언으로 통일).
- 안쪽 하위 모듈 구성은 매니페스트에 **나타나지 않는다**(블랙박스).
- **모듈 홈 = 모듈 디렉터리**다 — 매니페스트·코드·역할·작업 파일·안쪽 층이 한곳에 있다(`command`도 홈 기준). 팩(원본 틀)을 설치하면 `.taskforce/homes/<ID>/`에 복사돼 홈이 되고, 홈 전체는 프로젝트 버전 관리 밖이다(`.gitignore`의 `homes/`, T-0094). 다만 프로젝트 폴더가 git 최상위(인스턴스 레포)면 엔진이 **설정 영역**을 경로를 지정해 자동 커밋한다(issue #403) — 층 `config.toml`·`rules.md`와 각 홈의 `CHARTER.md`·`RULES.md`·`GOALS.md`·`MODULE.md`·`module.toml`·`agent.toml`·`skills/`·`tools/`·`scripts/`·`schemas/`·`knowledge/`. 모듈 실행이 끝나면 작성자 = 그 모듈, 메시지 = 실행·티켓 ID·종류. 실행과 무관한 변경은 5분마다(모듈 실행이 없을 때) 작성자 `@outer`. 업그레이드 시험 직전에도 한 번(`@engine`, DB 사본과 짝). 실행 상태(`notes/`·`work/`·`tickets.db`·`events.jsonl`·`runs/`·`backups/`·`secrets.toml`)는 담지 않고, push하지 않는다. 자기 `.git`이 있는 홈은 담지 못해 건너뛴다(사건 `vcs.home_skipped` — 모듈은 그 `.git`을 지울 수 없으니, 이유에 사람이 bundle로 보관한 뒤 지우는 명령 두 줄을 담는다. 엔진은 지우지 않는다). 사건: `vcs.committed`·`vcs.commit_failed`·`vcs.off`(레포가 아님).
- **매니페스트는 계약과 내부로 나뉜다(T-0094)** — 엔진은 깨울 때마다 홈의 `module.toml`을 다시 읽는다.
  - **내부**(`run`·`timers`·`prefix`): 바로 반영(`prefix`는 새 티켓부터). 모듈이 자기 실행 방식·내부 구조(taskforce 중첩 포함)를 다시 등록 없이 스스로 바꾼다.
  - **계약**(`accepts`·`secrets`·`id`): 등록값을 쓴다. 홈에서 바꾸면 그 층 Leader에 incident가 가고, 승인 후 등록 담당(DV)이 반영한다 —
    **받는 종류 추가와 받는 종류 스키마의 형식 변경은 Leader 승인, 받는 종류 빼기·secrets는 사람 승인**(issue #178·#185 — 받는 형식은 모듈이 Leader와 협의해 정한다).
    결과의 `relaxed`는 형식 변경 중 필수 칸만 뺀(`required` 목록만 줄고 다른 것은 그대로) 종류 — 받던 데이터를 모두 계속 받는 완화다. 엔진이 차이와 승인 티켓(done 된 decision, `data.module`)을 기계적으로 확인한다. `id`는 바꿀 수 없다(새 모듈로 설치).
- **승인 티켓 조건**(`--approval`, issue #133): 모든 명령에 공통으로 ① `kind` = `decision` ② `status` = `done` ③ `data.module`에 대상 모듈이 들어 있음(모듈 하나, 쉼표 목록 `"AU, LN"` 또는 배열 — 여러 모듈을 한 티켓으로 승인할 수 있다, issue #163).
  ④ 누가 답해야 하는지는 명령·변경마다 다르다. 사람 승인 = `@up`으로 올라가 사람이 done 한 decision. Leader 승인 = 그 층 Leader가 받아 done 한 decision(사람 승인도 된다). report나 Leader가 done 한 decision은 사람 승인이 아니다.
  - **`data.approves`**(issue #409): `data.module`이 있는 `@up` decision은 무엇을 승인받는지 밝힌다 — `charter`(R&R 변경) · `contract`(계약 변경) · `install`(설치·코드 갱신) · `uninstall`(빼기) 중 하나. 없거나 다른 값이면 보낼 때 거절한다.
    `charter`면 홈 `CHARTER.md`가 등록본과 같아도 `data.charter`가 있어야 한다. 모듈 등록에 쓸 승인이 아니면 `data.module`을 뺀다. `@up`이 아닌 decision에는 요구하지 않는다.

  | 명령 | 필요한 승인 |
  |---|---|
  | `tf install <팩>` (새 설치) | 사람 |
  | `tf install <팩> --upgrade` | 코드만 바뀌면 Leader · 계약이 바뀌면 `update-contract`와 같음 · 팩 `CHARTER.md`가 등록본과 다르면 `data.charter`도 |
  | `tf update-contract <모듈>` | 받는 종류 추가·형식 변경만이면 Leader(issue #178·#185) · 받는 종류 빼기·secrets면 사람 · `summary`·`version`(계약 밖 소개 값)만 바뀌어도 이 명령으로 반영, Leader(issue #140) |
  | `tf update-charter <모듈>` | Leader + `data.charter`(Leader 자신의 R&R은 사람) — 2-2절 |
  | `tf uninstall <모듈>` | 사람 |

  **코어 팩에서 온 형식 변경은 승인 없이 엔진이 반영한다**(issue #221). 엔진은 시작할 때마다 코어 팩(`taskforce/packs/<ID>`)의 받는 형식을
  지난번에 본 것과 종류별로 비교한다. 팩이 바꾼 종류 가운데 모듈이 팩을 그대로 따르던 것(등록본 = 지난 팩, 홈 = 등록본, 스키마 경로 = 팩)은
  팩의 스키마 파일을 홈에 복사하고 등록본도 맞춘 뒤, Leader에 incident(`data.kind = "pack_contract"`) 하나로 알린다.
  받는 종류 추가·빼기·secrets와 모듈이 다르게 둔 종류는 위 표의 승인 절차를 그대로 따른다. 처음 시작할 때는 지금 팩을 기록만 한다.
  계약 밖 팩 파일(MODULE.md·skills/·tools/ 등)도 같다(issue #317): 팩이 바꾼 파일 가운데 홈 파일이 지난 팩과 그대로 같은 것은
  엔진이 새 팩 내용으로 덮어쓰고, 지난 팩에도 홈에도 없던 새 파일은 홈에 복사한다(issue #376). 업그레이드 티켓의 `## 바뀐 코어 팩 파일`에 "엔진이 홈에 반영함"으로 적는다(업그레이드 티켓이 없으면
  incident `data.kind = "pack_files"` 알림). `CHARTER.md`·`schemas/`·설정(`agent.toml`·`module.toml`, issue #314), 모듈이 고치거나 지운 파일은 건드리지 않는다.

  **코어 팩의 설정 파일(`agent.toml`·`module.toml`) 변경은 묻기만 한다**(issue #314). 엔진·SDK는 홈의 파일만 읽어서 팩에 새로 생긴
  `[gates]`·모델·도구는 저절로 들어가지 않는다. `tf engine-upgrade`(주기 업그레이드 포함)가 base를 옮길 때, base 뒤로 팩 파일(CHARTER.md 밖 —
  R&R은 위 승인 절차)이 바뀐 설치 모듈마다 Leader에 마이그레이션 incident(`data.kind = "pack_settings"`, 차이 포함) 하나를 보낸다.
  홈의 같은 파일이 이미 새 팩과 같거나, 위 자동 복사가 맡을 파일(홈 = 지난번 팩)은 넣지 않고, 남는 파일이 없으면 보내지 않는다(issue #368).
  설정 밖 파일은 홈만의 변경과 겹치지 않으면 옛 팩·홈·새 팩을 3방향 병합해 홈에 쓰고 `module.pack_files_updated`(`merged`)만 남긴다 —
  겹칠 때만 묻는다(issue #425).
  `data.files`에 설정·계약(`agent.toml`·`module.toml`·`schemas/`)이 하나라도 있으면 Leader를 깨우고, 없으면 알림(`fyi`)으로 보낸다(issue #554).
  Leader가 꺼내기 직전(`claim`·`claim_fyi`)에 다시 보아 `data.files`가 모두 홈 = 새 팩이면 엔진이 claude 없이 done으로 닫는다(issue #406).
  묻는 파일은 엔진이 홈을 합치거나 덮어쓰지 않는다 — 반영할지는 Leader·모듈이 정하고 기존 절차로 고친다.

  거절 메시지는 어느 조건이 모자란지와 그 티켓의 실제 값을 적는다(예: `UP-9는 report — 승인 티켓은 decision이어야 해요`). 같은 조건은 `tf <명령> --help`에도 있다.

### 2-2. 모듈 홈의 규칙 문서 — R&R · 규칙 · 목표 · 플레이북 (issue #54)

모듈을 움직이는 기준은 넷이고, **위에서부터 겹쳐 쌓는다**. 아래는 위를 더 엄격하게 만들 수만 있고 풀 수는 없다. 부딪히면 위가 이긴다.
엔진은 쌓아서 전달만 하고(`rules` API) 판단하지 않는다 — 충돌은 AU가 감사에서 짚는다.

| 우선 | 무엇 | 파일 | 정하는 쪽 | 모듈이 고치나 | 안쪽 층으로 |
|---|---|---|---|---|---|
| 1 | 이어받은 규칙 | 안쪽 층 `.taskforce/rules.inherited.md` | 바깥(연결부가 내려 줌) | 못 고침 | 그대로 이어짐 |
| 2 | 층 규칙 | 층의 `.taskforce/rules.md` | 그 층의 바깥(층 0은 사람) | 못 고침 | 이어짐 |
| 3 | **모듈 R&R** | 홈의 `CHARTER.md`(미션·책임·결정권·금지) | 모듈 바깥 — 설치 때 등록, 변경은 그 층 Leader 승인 | **못 고침**(등록본을 씀) | 이어짐 |
| 4 | **모듈 규칙** | 홈의 `RULES.md` | 모듈 자신 | 고침(다음 실행부터) | 이어짐 |
| 5 | **모듈 목표** | 홈의 `GOALS.md` | 모듈 자신(R&R 범위 안에서) | 고침(다음 실행부터) | 안쪽 Leader의 기본 목표 |
| — | 플레이북 | 홈의 `MODULE.md`(일하는 절차) | 모듈 자신 | 고침 | 안 이어짐 |

```mermaid
flowchart TD
  A["층 0 규칙 (사람)"] --> B["모듈 M의 R&R (바깥이 정함)"]
  B --> C["모듈 M의 규칙 (M이 정함)"]
  C --> D["M 안쪽 층의 규칙 (안쪽 Leader의 바깥 = M이 더함)"]
  D --> E["안쪽 모듈 X의 R&R"]
  E --> F["X의 규칙"]
```

- **R&R 지키기**(계약과 같은 방식): 설치·처음 등록 때 홈의 `CHARTER.md`를 엔진이 등록본으로 저장한다(`module.charter_registered`). 다시 등록해도 덮어쓰지 않는다.
  홈에서 고쳐도 등록본을 쓰고, 그 층 Leader에 incident를 보낸다(`module.charter_drift`, 같은 내용이면 한 번, data.kind = `charter_drift`).
  그 모듈의 승인 흐름이 열려 있으면(data.module이 그 모듈인 열린 decision, 또는 등록 담당의 열린 `update_charter`·`update_contract` ops) incident는 보내지 않고 사건만 남긴다 — 흐름이 거절·취소되면 다음 깨어남 때 보낸다(계약 drift도 같다, issue #191).
  등록본이 바뀌면(반영·업그레이드) 그 모듈의 끝나지 않은 이 incident는 엔진이 취소한다(이미 꺼냈으면 취소 요청).
- **R&R 변경 승인**: 그 층 Leader가 done 한 `decision`(또는 `@up`으로 올라간 decision)에 `data.module`과 `data.charter`가 있어야 한다.
  `data.charter` = 승인한 `CHARTER.md` 전문 또는 sha256 앞 12자 이상 — 엔진이 반영할 내용과 같은지 확인한다(승인한 것과 다른 내용이 들어가지 않게).
  **Leader 자신의 R&R은 사람 승인**(`@up`). `@up` decision의 `data.module` 중 홈 `CHARTER.md`가 등록본과 다른 모듈이 있으면
  `data.charter` 없이는 보낼 때 거절한다 — 사람이 승인한 뒤에야 반영에서 거절되지 않게(issue #377).
  `data.approves` = `charter`인 `@up` decision은 홈을 아직 안 고쳤어도 `data.charter` 없이는 거절한다(issue #409) — 먼저 홈을 고치고 묻는다.
  `data.charter`가 있는 decision은 받는 쪽과 무관하게 보낼 때 본다(issue #405): `data.module`은 모듈 하나(R&R 승인은 모듈마다 decision 하나),
  값은 그 모듈 홈 `CHARTER.md` 전문 또는 `home_hash` 앞 12자 이상. 홈이 등록본과 같으면(팩 승인 — install·upgrade) sha256 앞 12자 이상 꼴인지만 본다. 반영은 등록 담당이 `update_charter`로, 그러면 엔진이 `module.charter_updated`(누가·승인 티켓·sha256·첫 줄 요약)를 남긴다.
  **Leader는 이 사건을 사람에게 가는 보고(매일 보고 또는 `@up` report)에 반드시 넣는다.**
- **옛 설치본 옮기기**: `CHARTER.md` 없이 설치된 모듈은 R&R 없이 동작한다. 홈에 `CHARTER.md`를 두면 incident(`first: true`)가 가고,
  Leader 승인 뒤 `update_charter`가 첫 등록을 한다. 팩에 `CHARTER.md`가 생긴 경우 `install --upgrade`도 같은 승인(`data.charter`)으로 등록본을 바꾼다.
- **규칙·목표**: 모듈이 홈에서 바로 고친다. 엔진은 깨울 때마다 비교해 바뀌었으면 `module.rules_changed`·`module.goals_changed`(글자 수·첫 줄 요약)를 남긴다 — Leader·AU가 본다.
- **안쪽 층**(8절): 연결부가 바깥 `rules`의 `inheritable`(바깥 쌓인 규칙 + 이 모듈의 R&R + 이 모듈의 규칙)을 안쪽 `rules.inherited.md`로,
  `goals`를 안쪽 `goals.inherited.md`로 내려 준다. 안쪽 Leader에 `GOALS.md`가 없으면 이것이 기본 목표가 된다.
  - **새 모듈 설치**는 사람 승인(생애주기 D13).

## 3. 티켓 봉투 — 플랫폼이 아는 필드는 이것뿐

| 필드 | 뜻 | 누가 채우나 |
|---|---|---|
| `id` | 그 층의 티켓 프로젝트 안에서 유일(층마다 ID 공간이 따로). **`<인스턴스>.<받는 쪽 접두어>-<번호>`**(`moonlet.AU-123`, 0 채우기 없음) — 인스턴스는 `config.toml`의 `instance`, 받는 쪽 접두어는 모듈은 매니페스트 `prefix`, 사람에게 올라가는 것(`@up`·`@up:AU`)은 `UP`. 번호는 접두어마다 따로 센다. 조회는 접두어 없는 줄임(`AU-123`, 지금 인스턴스로 본다)과 옛 티켓(`T-000123`, 인스턴스 접두어 없음)도 그대로 받는다. 다른 인스턴스 접두어가 붙은 ID는 거절(issue #36·#326) | 플랫폼 |
| `from` | 보낸 주소 | **플랫폼이 토큰으로 기입(사칭 불가)** |
| `to` | 받는 주소 | 보낸 쪽 |
| `kind` | 종류(일의 내용) — 받는 쪽 매니페스트에 선언된 것만. **플랫폼이 미리 정한 종류는 없다** | 보낸 쪽 |
| `priority` | P0~P3 | 보낸 쪽(기본 P2) · 에이징은 플랫폼 |
| `status` | todo · doing · paused · done · dropped · cancelled (`paused` = 보낸 쪽이 멈춤, 4-3) | 전이 규칙(4절) |
| `blockers` | **이 티켓이 끝나기를 기다리는 다른 티켓들(여러 개 가능)** — 같은 층의 어느 모듈 큐에 있든. **전부** 끝나야 이 티켓을 다시 꺼낼 수 있다 | 이 티켓의 주인(받는 쪽). 예외: 보낸 쪽이 만들 때 `--after`로 건 것 — 하나라도 dropped·cancelled면 엔진이 이 티켓을 취소한다(issue #281) |
| `refs` | (선택) 이 티켓이 기대는 **전제** 티켓들 — 그 티켓이 취소·포기·대체되면 "전제 변경" 알림(4-2) | 보낸 쪽 |
| `title` | **필수.** 한 줄 요약(무엇을, 왜) — 줄바꿈 없이 80자까지(issue #105) | 보낸 쪽 |
| `body` | **필수.** 사람과 모듈이 함께 읽는 **마크다운 글** — 배경·할 일·근거. 비어 있으면 안 된다 | 보낸 쪽 |
| `data` | (선택) 기계가 읽는 JSON 값(번호·해시·옵션 등) — **받는 쪽 스키마로 검증**, 의미는 받는 쪽이 해석. 없으면 `{}` | 보낸 쪽 |
| `attachments` | 첨부 참조 목록 | 보낸 쪽 |
| `result` | 완료·포기 결과 — 마크다운 글, **첫 줄은 한 문장 요약**. 받는 쪽은 항상 적는다 — 모듈이 비워 done·drop 하면 엔진이 거절한다(issue #185) | 받는 쪽 |
| `progress` · `progress_at` | doing 중 "지금 하는 일" 한 줄(최대 200자, 줄바꿈 없음)과 갱신 시각. 갱신할 때마다 log에 `progress`로 쌓여 이력이 되고, 끝나면(done·dropped·cancelled) 비운다(issue #37) | 받는 쪽(주인) |
| `log` | 이 티켓에 붙는 사건 기록 — **블로커가 해소되면 그 티켓의 결과·첨부가 여기 복사된다** | 플랫폼 |
| `thread` | **진행 스레드** — 사람·모듈이 읽는 글을 시간순으로 이어 쓴 기록(issue #46). 항목 = `seq`·`at`·`author`·`type`(`note`·`progress`·`error`·`system`)·`text`(여러 줄, 최대 4000자), 첨부가 붙은 글은 `attachments`(`hash`·`name`·`size`·`mime`, issue #292). 이어 쓰기만 되고 고치거나 지울 수 없다. 엔진이 실행 시작·끝, 상태 전이, 블로커, 기한, 실패와 그 에러를 자동으로 붙인다(DATA 2절). `get`·`tf show`·대시보드는 전체를 준다. claude SDK는 모듈 프롬프트에 골라 넣는다 — `comments`(주인이 아닌 쪽의 note 전부, 요청 쪽 지시) · `notes`(주인 note, 최근 것부터 길이 상한) · `errors`(앞선 실행 이후의 error), `system`·`progress`는 뺀다(issue #135) | 주인·보낸 쪽(`note`), 사람, 플랫폼 |
| `trace` | 층을 넘나드는 추적 ID(올리기·블로커 해소에 그대로 이어짐) | 플랫폼 |
| `run` | 이 티켓을 잡고 있는 실행 ID(doing일 때) | 플랫폼 |
| `deadline` | (선택) 보낸 쪽의 희망 기한 — 넘겨도 멈추지 않는다(4-1) | 보낸 쪽 |
| `fyi` | (선택) 응답이 필요 없는 알림이면 `true` — 받는 모듈을 이것만으로 깨우지 않고 다음 실행에 함께 넘긴다(7절, issue #258). `blocks`와 함께 못 쓴다 | 보낸 쪽 |
| `created_at` · `started_at` · `updated_at` | 시각 | 플랫폼 |

**글과 값을 나눈다(issue #105)** — 사람이 읽을 것은 `title`·`body`, 기계가 읽을 것은 `data`에 둔다.
플랫폼은 형식만 본다: `title`이 비었거나 여러 줄이거나 80자를 넘으면, `body`가 비었으면 거절한다. 글을 잘 썼는지는 판단하지 않는다(원칙 3).
- **옛 형식**: `title`·`body` 없이 JSON만 보내면(옛 `body`가 JSON이던 호출) 그 값을 `data`로 보고, `title`·`body`를 data에서 채운다
  — `title`은 `title`·`summary`·`question`·`text`·`reason`·`problem`·`action` 칸 중 처음 있는 것의 첫 줄(없으면 "<kind> 티켓"),
  `body`는 data의 칸을 마크다운 목록으로. issue #105 이전에 만든 티켓도 엔진이 처음 열 때 같은 규칙으로 옮긴다.

**종류(kind)는 전부 받는 모듈의 어휘** — 플랫폼은 형식(스키마)만 검사한다(T-0014). 플랫폼이 미리 정해 둔 종류는 없다.
- **timer**: 때가 되면 `@timer`가 보낸 티켓이 내 backlog에 들어온다. kind = 구독 이름(예 `retro`).
- **결정·보고**: `decision`·`report`는 플랫폼 예약어가 아니라 **Leader와 사람이 받는다고 선언한 종류**다. 사람도 매니페스트 한 장을 가진다.
- 사람 inbox에 들어가는 것은 최상위 층의 `@up`·`@up:AU`뿐이다 — 종류가 아니라 **주소 규칙**(1절)으로 정해진다.

### 3-1. 블로커 — 외부에 맡긴 일은 별도 티켓, 내 티켓엔 블로커로 건다

```
내 업무의 시작 = 티켓 A
  └ 처리하다 외부에서 해줘야 할 일이 생김
      → 외부 모듈에 티켓 R을 만들어 던지고, A의 블로커에 R을 등록   send(ST, recall, …, blocks=A)
      → A는 내려놓아진다(todo). 블로커가 남은 동안은 큐에서 꺼내지지 않는다
  R 종료(done · drop · 취소) → A의 블로커 하나 해소 + R의 결과·첨부가 A의 log에 복사
  A의 블로커가 전부 해소 → A는 원래 우선순위 그대로 다시 꺼낼 수 있게 됨 → 모듈은 A만 읽고 이어서 일한다
```

- **블로커는 여러 개** — A 하나에 R1·R2·R3를 걸 수 있다(`send`를 여러 번, 또는 `block`). 하나씩 끝날 때마다 결과가 A의 log에 쌓이고, **전부** 끝나야 A를 꺼낸다. 반대로 R 하나가 A·B 여러 티켓의 블로커일 수도 있다(끝나면 모두에게 결과가 복사된다).
- **큐에서 꺼내는 규칙은 하나** — 블로커가 남은 티켓은 건너뛴다. 순서: 우선순위 → 이미 시작한 일(`started_at` 있음) → inbox → backlog → 오래된 것.
- **회신 티켓·재개 사건·`blocked` 상태가 따로 없다.** "막힘"은 상태가 아니라 "todo인데 블로커가 남음"이라는 사실이다.
  **예외 하나(issue #514·#537)**: R이 끝났는데 A가 **이미 닫혀 있거나**(done·dropped·cancelled) **R의 결과로 자동으로 닫히면**(아래 "결과로 닫기") 결과를 읽을 실행이 없다. 이때만 엔진(`@engine`)이 A의 주인 모듈에 알림(fyi — 따로 깨우지 않고 다음 실행에 함께) 티켓을 하나 보낸다. 종류·data는 A와 같고, refs는 A·R, R의 첨부가 붙고, log에 R의 `blocker_resolved`(`closed_waiter` = A)가 실린다 — 모듈은 블로커가 풀려 다시 온 티켓처럼 읽는다. A가 열린 채 남으면 지금처럼 A의 log에만 쌓인다.
- **결과는 내 티켓에서 읽는다** — 남의 티켓을 들여다볼 필요 없이 A의 log에 R의 결과가 붙는다.
- **실패도 해소로 친다** — R이 포기·취소로 끝나도 A의 블로커는 풀린다(영원히 막히지 않게). 어떻게 할지는 A를 다시 꺼낸 모듈이 log를 보고 정한다.
- **결과로 닫기(선택, issue #280)** — 블로커를 걸 때 `close_on_done`(`tf send … --blocks A --close-on-done`, `tf block A R --close-on-done`)을 주면, R이 **done**으로 끝나고 A에 남은 블로커가 없을 때 엔진이 A를 깨우지 않고 바로 done으로 닫는다. A의 결과는 `R 결과:` 한 줄 + R의 결과, R의 첨부도 A에 붙는다(`by` = `@engine`). 결과에 남은 판정·할 일이 묻히지 않게 A의 주인 모듈에 위 예외의 알림(fyi)이 하나 간다(issue #537). R이 `dropped`·`cancelled`이거나 다른 블로커가 남았으면 지금처럼 깨운다. A의 주인이 A를 마지막으로 꺼낸 뒤 주인 아닌 쪽(요청자·사람)이 A에 note를 썼어도 닫지 않고 깨운다 — 그 실행이 못 본 지시가 있기 때문이다(issue #294). 받은 일을 한 모듈에 그대로 넘기고 그 결과가 곧 답일 때 쓴다.
- **긴 명령을 맡기고 쉬기(`tf await`, issue #330)** — `tf await A [--group G] [--timeout 30m] [--then "<깨어나면 할 일>"] -- <명령…>`은 새 장치가 아니라 "엔진 내장 스크립트 워커 `@await`에게 가는 티켓 R(`AW-…`) + A의 블로커"의 줄임이다. 주인이 doing 중인 A에만, 명령은 부른 작업 폴더(모듈 홈 안)에서 그 모듈 실행과 같은 환경·비밀 값으로 claude 없이 돈다. 같은 `--group`은 층 안 모든 모듈이 함께 세어 config.toml `[await.groups]`의 수(없으면 1)까지만 동시에 돈다. 끝나면 R을 0이면 done·아니면(시간 초과 포함) dropped로 닫고, 결과는 맨 위 `--then` 글 + `exit`·`queued_s`·`run_s`·`log_tail`(끝 40줄, 더 길면 전문 첨부)이다. 엔진 재시작은 이 명령을 기다리지 않는다(자동 업그레이드가 예약한 재시작만 예약 뒤 30분까지 기다린다, issue #553) — 끊고, 다시 뜨면 실행을 잃은 R을 처음부터 다시 돌리니 명령은 다시 돌려도 같아야 한다. 원래 기한을 지키게 명령은 환경 변수 `TF_AWAIT_STARTED_AT`(처음 시작 시각, epoch 초)·`TF_AWAIT_ELAPSED`(그 뒤 지난 초)·`TF_AWAIT_RESTARTS`(다시 시작한 횟수)를 받고, 명령이 `sleep <초>` 하나뿐이면 엔진이 남은 초만 잔다. 다시 시작할 때마다 R 스레드에 기록하고, 결과에 `restarts`를 싣는다. 무엇을 고를지(그 자리에서·`await`·nested tf·층 스크립트 모듈)는 `tf guide`의 "긴 작업" 절.
- **R의 우선순위 기본값 = A의 우선순위** — 급한 정도가 그대로 전파된다(보낸 쪽이 바꿀 수 있음).
- **블로커는 같은 층의 티켓이면 무엇이든** — 남에게 던진 티켓, 내 backlog의 다른 티켓, 사람에게 올린 결정 티켓. 층을 넘는 것(`@up`으로 올린 결정)은 연결부가 만든 **거울 티켓**으로 같은 층 안에 존재한다(8-1).
- **"요청/전달" 구분이 필요 없어진다** — 결과를 기다리는 쪽이 있는지는 "누가 이 티켓을 블로커로 걸었나"로 드러난다. 오래 기다리는 문제는 고정 상한(브레이크)이 아니라 `deadline`으로 다룬다(4-1).

## 4. 상태 전이 — 플랫폼이 강제

```
todo ──take──▶ doing ──done──▶ done
                        ├─drop──▶ dropped
                        └─블로커를 걸면──▶ todo (블로커가 남은 동안 꺼내지지 않음)
todo ──cancel(보낸 쪽 · 그 층 Leader)──▶ cancelled
doing ──cancel──▶ "취소 요청"을 log에 + 주인을 깨움 → 주인이 정리하고 drop
supersede(R → R2) ──▶ R cancelled(log에 "대체: R2") + R을 블로커로 건 티켓들은 R2를 블로커로
refs가 가리키는 티켓이 취소·포기·대체됨 ──▶ "전제 변경"을 log에 + 주인·보낸 쪽을 깨움
done·dropped·cancelled ──▶ 이 티켓을 블로커로 건 티켓들: 블로커 해소 + log에 결과 복사
doing ──잡고 있던 실행이 정상 종료──▶ todo  (그냥 내려놓음 — 다음에 다시 꺼냄)
doing ──잡고 있던 실행이 비정상 종료·생존 신호 끊김──▶ todo  (실패 1회, 2회째면 dropped + 그 층 Leader에 incident)
doing ──잡고 있던 실행이 종료 코드 75(환경 실패)──▶ todo  (실패로 세지 않음, 모듈은 잠시 쉼 — 7절)
todo ──대기 초과(가동 시간 기준)──▶ 우선순위 한 단계 상승(에이징, 최대 P1)
deadline을 넘김 ──▶ 상태는 그대로, "기한 초과" 사건만 기록 + 기다리는 티켓을 한 번 깨움(4-1)
요청 쪽(주인 아닌 쪽) note ──▶ done·dropped면 todo로 다시 엶(log에 reopened_by_note) · 블로커 대기 todo면 한 번 깨움(issue #302)
todo·doing ──pause(보낸 쪽 · 그 층 Leader · 사람)──▶ paused  (하위 티켓도 함께, 4-3)
paused ──resume(같은 쪽)──▶ todo  (하위 티켓은 멈춘 채 — 주인이 고쳐 다시 진행)
paused ──cancel──▶ cancelled
```

- 주인이 doing인 티켓을 `done·drop`하거나 블로커를 걸 때, 마지막으로 꺼낸 뒤 요청 쪽 note가 왔으면 엔진이 **한 번** 거절하고 그 note 전문을 오류로 돌려준다 — 그 실행이 반영한 뒤 다시 하면 된다(issue #302). 주인 자신의 note·엔진 기록은 대상이 아니다.
- `take·done·drop`과 블로커 걸기·풀기는 **그 티켓의 주인(`to`)의 토큰으로만**. `cancel·supersede`는 **보낸 쪽과 그 층 Leader**만. `pause·edit·resume`은 **보낸 쪽과 그 위(그 층 Leader·사람)**만(4-3).
- 시각 기준은 단일 하트비트(가동 시간), 정기 일정은 벽시계(T-0012 후속 결정).

### 4-1. 시간 — 플랫폼은 "죽었나"만 보고, "늦었나"는 기다리는 쪽이 판단한다

일마다 걸리는 시간이 천차만별이라(조회 몇 초 ~ 리서치 몇 시간) 고정 처리 기한은 맞지 않는다. 그래서 셋으로 나눈다.

| 질문 | 누가 · 어떻게 |
|---|---|
| **죽었나?** (기계적) | 플랫폼. 꺼낸 티켓은 그 실행에 묶인다(`run`). oneshot은 프로세스 종료로, daemon·안쪽 플랫폼은 **생존 신호**(SDK가 자동으로 일정 간격 송신, 기본 60초)로 본다. 신호가 3번 연속 끊기면 죽은 것으로 처리. 일의 길이와 무관한 값이라 고정해도 된다 |
| **멈췄나?** (출력 없이 살아만 있음) | 모듈 내부. SDK 러너가 에이전트 출력이 오래 없으면 스스로 끊는다. 필요하면 매니페스트 `timeout`으로 모듈이 자기 안전 상한을 선언한다(선택) |
| **늦었나?** (판단) | **기다리는 쪽.** 보낸 쪽이 원하면 `deadline`을 준다. 넘기면 플랫폼은 아무것도 멈추지 않고 ① R의 log와 R을 블로커로 건 티켓들의 log에 "기한 초과"를 남기고 ② 그 티켓들을 **블로커가 남아 있어도 한 번 꺼낼 수 있게** 깨운다. 더 기다릴지·취소할지·다른 데 맡길지·위로 올릴지는 그 주인이 정한다 |

- 고정 상한으로 자르던 **브레이크는 없앤다** — 같은 문제를 기다리는 쪽 판단으로 푼다.
- 오래 걸리는 일 자체는 관찰 데이터(doing 경과 시간)로 보드에 드러나고, 병목 판단은 각 층 Leader·AU가 한다.

### 4-2. 낡은 티켓 — 누가 판단하고 어떤 도구로 고치나 (T-0067)

다른 티켓의 결과나 바깥 입력 때문에 이미 있는 티켓이 무효가 되거나 바뀌어야 할 때가 있다. **무효 판단은 맥락을 가진 쪽이 하고, 플랫폼은 도구만 준다.**

| 누가 | 언제 | 도구 |
|---|---|---|
| 보낸 쪽 | 내 필요가 바뀌었을 때(다른 결과로 불필요해짐 등) | `edit`(doing이면 `pause` 뒤, 4-3) · `cancel` · `supersede` |
| 주인(받은 쪽) | 꺼내 보니 전제가 깨져 있을 때 | `drop`(이유를 적음) → 기다리던 쪽이 log를 보고 다시 낸다 |
| 그 층 Leader | 층 전체에 영향을 주는 변화(구조 결정 변경, 바깥에서 온 새 정보) | 층의 모든 티켓에 `pause` · `edit` · `resume` · `cancel` · `supersede` — 기록·정기 보고에 남고 AU가 감시 |

- **`refs`(전제)로 이어진 영향은 플랫폼이 기계적으로 알린다** — 전제 티켓이 취소·포기·대체되면 주인과 보낸 쪽을 깨운다. 판단은 깨어난 쪽이 한다.
- `refs`로 이어지지 않은 영향은 플랫폼이 알 수 없다 — Leader가 바깥 입력을 받을 때와 주기 회고(timer)에서 쓸어 담는다.
- 처리 중인 일은 강제로 끊지 않는다(모듈은 블랙박스) — 취소는 "요청"으로 전달되고 주인이 정리한다. 지시를 고칠 때는 먼저 멈춘다(4-3).

### 4-3. 멈추고 고쳐 다시 진행하기 — `pause` · `edit` · `resume` (issue #384)

지시가 틀렸을 때 취소하고 정정 티켓을 새로 보내면 티켓이 늘고, 이미 나눠 준 하위 티켓에는 고친 내용이 닿지 않는다. 그래서 그 티켓을 그 자리에서 멈추고, 고치고, 다시 진행한다.

```
pause(T)  ── T와 하위 티켓: todo·doing ──▶ paused   (큐에서 꺼내지지 않음)
edit(T)   ── todo·paused인 T의 title·body·data·priority·deadline·refs·attachments를 고침
resume(T) ── T: paused ──▶ todo + 주인을 깨움       (하위 티켓은 paused 그대로)
주인      ── 고친 T와 멈춘 하위 티켓을 견줘 하위 티켓을 edit → resume (필요 없으면 cancel)
```

- **권한** — 보낸 쪽(`from`)과 그 위(그 층 Leader, 사람 `@outer`). 하위 티켓의 보낸 쪽은 T의 주인이므로 주인이 하위 티켓을 고치고 다시 진행할 수 있다.
- **하위 티켓** — T가 (건너서도) 기다리는 열린 블로커 가운데, 기다리는 쪽 주인이 보낸 모듈 티켓. 남이 보낸 블로커·사람 결정(`@up`)·`tf await`는 멈추지 않는다.
- **도는 실행은 끊지 않는다** — 실행은 안전한 지점, 곧 그 티켓으로 진행하는 다음 `tf` 호출(`progress`·`done`·`drop`·블로커 걸기)에서 멈춘다. 엔진이 그 호출을 "멈췄어요 — 한 일을 note로 남기고 실행을 끝내세요"로 거절한다. `note`는 그대로 쓸 수 있다. 실행이 끝나도 티켓은 `paused`에 머문다(내려놓기·실패 세기 없음).
- **`edit`은 todo·paused만** — doing이면 거절하고 먼저 `pause`를 요구한다. 고치기 전 값은 log `edited`(`by`·`fields`·`before`)와 스레드에 남는다. 옛 `amend`는 없어졌다(`edit`이 대신한다).
- **`resume`** — T를 todo로 돌리고, 멈춘 하위 티켓(블로커)이 남아 있어도 주인을 **한 번** 깨운다. 멈춘 하위 티켓 목록은 log `resumed`(`paused_sub_tickets`)와 스레드에 있다.
- `paused`인 티켓도 `cancel`·`supersede`할 수 있다. 끝난 상태가 아니므로 블로커로 기다리는 쪽은 계속 기다린다.
- 층을 넘으면 거울을 따른다(8-1) — 바깥 T가 멈추면 연결부가 안쪽 T′를 멈추고, 다시 진행되면 바깥에서 고친 title·body·data·priority를 T′에 옮긴 뒤 T′를 다시 진행한다.

## 5. 티켓 API — 모듈이 바깥과 통하는 유일한 통로

| 연산 | 설명 |
|---|---|
| `inbox(filter?)` · `backlog(filter?)` | 내 큐 보기. 블로커가 남은 티켓은 "막힘"으로 보이고 꺼내지지 않는다 |
| `next()` | 다음에 할 티켓 하나(3-1의 순서) |
| `take(id)` | 꺼내기 — 이번 실행에 묶임 |
| `claim()` | `next()` + `take()`를 한 번에 — 같은 모듈의 실행이 동시에 불러도 한 티켓은 한 실행만 쥔다. 없으면 null(`tf claim`, issue #52) |
| `claim_fyi()` | 쌓인 알림(`fyi`) 티켓을 모두 이번 실행으로 꺼낸다(블로커가 남은 것은 빼고, 오래된 순서) — SDK가 claim 뒤에 불러 "함께 온 알림"으로 넘긴다(issue #258) |
| `alive()` | 생존 신호(daemon용, SDK가 자동 송신) |
| `progress(id, text)` | 진행 상태 한 줄 갱신 — 주인만, doing일 때만. 이전 값들은 log와 스레드(`progress` 항목)에 남는다(`tf progress <id> "<한 줄>"`) |
| `note(id, text, attachments?)` | 진행 스레드에 글 이어 쓰기 — 그 티켓의 주인·보낸 쪽만(사람은 어느 티켓이든), 여러 줄, 최대 4000자. 끝난 티켓에도 쓸 수 있다. `attachments`(`sha256:` 참조)는 그 글에만 붙고 티켓 `attachments`는 바뀌지 않는다 — 그 티켓의 양쪽이 `attachment`로 열 수 있다(issue #292). 관찰 기록에 `ticket.note`(작성자·종류·첫 줄만)(`tf note <id> "<글>" [--attach R]…`, issue #46) |
| `logs(run)` | 실행 로그 전문(stdout·stderr, 아주 길면 끝부분) — 그 실행의 모듈·그 층 Leader·AU만(`tf logs <R-…>`, 사람은 `taskforce logs <project> <R-…>`) |
| `done(id, result, attachments?)` · `drop(id, reason)` | 끝내기 · 포기 — result는 마크다운, 첫 줄은 한 문장 요약(`tf done <id> --result-file <파일>`도 된다) |
| `block(id, ticket, close_on_done?)` · `unblock(id, ticket)` | 이미 있는 티켓을 블로커로 걸기 · 풀기. `close_on_done`은 3-1 "결과로 닫기"(`send`의 `blocks`에도 같은 인자). 고리가 생기면 거절(issue #168). `ticket`이 블로커를 따라 건너서 사람 결정(@up)을 기다리면 걸되 결과에 `warning`(기다림 경로)을 붙이고 CLI가 stderr에 보인다(issue #176) |
| `send(to, kind, title, body, data?, blocks?, priority?, attachments?, deadline?, dedupe?, fyi?)` | 보내기(`fyi=true` = `tf send --fyi`, 응답이 필요 없는 알림 — 7절)(`to`의 매니페스트로 kind 검사, data를 schema로 검사). `blocks=A`면 만든 티켓을 내 티켓 A의 블로커로 등록 — 한 번에. CLI: `tf send /DV engine-fix --title "…" --body-file note.md --data '{"issue": 94}'`(`--body-file -`이면 표준 입력). `dedupe=true`면 같은 trace·받는 주소·kind이고 근거(`data.approval`이 같거나 refs가 겹침)·title(공백 차이 무시)도 같은 열린 티켓이 있을 때 새로 만들지 않고 `{"id": 그 티켓, "existing": true}`를 돌려준다(`blocks`는 그 티켓에 건다), 아니면 `{"id", "existing": false}` — CLI는 기본으로 켜고(`--allow-duplicate`로 끔) stdout에는 ID만, 기존 티켓이면 stderr에 알린다(issue #180). title이 다르면 같은 근거여도 다른 일로 보고 새로 만든다(issue #304). 새로 만들었으면 `similar`로 겹침을 물어 stderr에 경고한다(issue #174) |
| `similar(id)` | 같은 trace·받는 주소·kind로 앞서 나가 아직 열려 있거나 30분 안에 끝난 티켓 목록(`id`·`status`·`from`·`same_basis` = `data.approval`이 같거나 refs가 겹침) — `get`과 같은 사람만 |
| `escalate(title, body, data?, blocks?)` | `send(@up, decision, …)`의 줄임 — Leader만 |
| `pause_ticket(id, reason?)` · `resume_ticket(id, reason?)` | 티켓(과 하위 티켓) 멈추기 · 다시 진행 — 보낸 쪽·그 층 Leader·사람(4-3). 결과에 `paused_sub_tickets`(`tf ticket pause|resume <id> [--reason ..]`) |
| `edit(id, title?, body?, data?, priority?, deadline?, refs?, attachments?)` | 고치기(준 것만 바꾸고, refs·attachments는 준 목록으로 통째로 바꿈) — todo·paused만, doing이면 먼저 pause. 고치기 전 값은 log·스레드에(`tf ticket edit <id> …`, 4-3). 옛 `amend` 대신 |
| `cancel(id, reason)` | 취소 — todo면 바로 cancelled, doing이면 "취소 요청"(주인이 정리 후 drop) |
| `supersede(id, 새 티켓 내용)` | 바꿔 끼우기 — 새 티켓을 만들고 옛 티켓을 cancelled, 걸려 있던 블로커는 새 티켓으로 옮김 |
| `get(id)` | 내가 보냈거나 받은 티켓 조회(`log`·`thread` 포함). 내가 받은 티켓의 `refs`에 든 티켓도 읽기 전용으로 연다(issue #343). 그 층의 ST는 층의 모든 티켓을 읽기 전용으로 연다 — 첨부 파일과 관찰 기록은 아니다(issue #559) |

## 6. 기본 서비스 (모든 층에 같은 방식)

| 서비스 | 연산 | 비고 |
|---|---|---|
| **큐** | `queue.create(name)` · `queue.put(name, item)` · `queue.pop(name)` · `queue.ack/nack` | 모듈 **내부 전용** 큐. 바깥에서 안 보이고, 바깥 AU의 감사 대상도 아님 |
| **timer tick** | 매니페스트 `[[timers]]` 선언 · `timers(module?)` · `tf timers [module]` | 때가 되면 `@timer`가 보낸 티켓(kind = 구독 이름)이 내 backlog에. 바꾸려면 매니페스트를 갱신. `timers`는 엔진에 지금 잡힌 타이머(`module`·`name`·`every`초 또는 `cron`·`next_at` 지역 시각)를 보여 준다 — 읽기만, 모든 모듈(issue #146) |
| **첨부** | `attach.put(file) → ref` · `attach.get(ref)` | 변경 불가 보관. 티켓에 실어 보낸 상대만 읽기 가능 |
| **첨부 공유** | `share(ref, name?) → {ref, url}` · `tf share <file>`(첨부하고 공유까지) | 사람에게 가는 HTML 보고서를 링크로 주려고(issue #102). 층 `config.toml`의 `share`(사람이 정하는 명령 — 파일 경로를 마지막 인자로 받아 stdout 첫 줄에 링크)를 첨부 사본 경로로 부른다. `share`가 없으면 `url`은 null(첨부만). 관찰 기록에 `attachment.shared` |
| **디렉터리** | `directory()` | 내 층의 모듈 목록 + 각자의 `summary`·받는 kind·스키마 + 동시 실행 수(`concurrency`) + 멈춤 여부(`paused`, 멈췄으면 `paused_by`·`paused_reason`·`paused_at`) |
| **멈추기·다시 켜기** | `pause(module, reason?)` · `resume(module, reason?)` · 사람은 `taskforce module pause/resume <project> <module>` | 사람이나 그 층 Leader만(issue #27). 멈춘 모듈은 깨우지 않지만 티켓(타이머 티켓 포함)은 쌓이고, 다시 켜면 처리된다. 관찰 기록에 `module.paused`·`module.resumed`(누가·왜). 엔진이 연속 2회 실패로 멈출 때도 같은 형식(`by: "@engine"`) |
| **인스턴스 전체 멈춤** | 사람만 `taskforce instance pause/resume <project>` | issue #448. 멈춘 동안 새 실행을 시작하지 않고(도는 실행은 끝까지), 타이머 티켓을 만들지도 쌓지도 않고, 자동 업그레이드를 하지 않는다. 티켓(사람 지시 포함)은 받아 두고 사람 창구 응답에 `notice`를 준다. 다시 켜면 tf를 한 번 올린 뒤 실행을 풀고, 타이머는 켠 시각부터 다음 회차. 관찰 기록 `instance.paused`·`instance.resumed`·`instance.resume_upgraded` |
| **모듈 빼기** | `uninstall(module, approval)` · `tf uninstall <module> --approval <T>` | 등록 담당만, 새 모듈 설치와 같은 사람 승인(`@up`으로 올라간 done decision, `body.module` = 대상)(issue #124). 타이머를 지우고 디렉터리에서 빼며, 그 모듈에 남은 todo·doing 티켓은 취소한다(기다리던 쪽은 블로커가 `cancelled`로 풀린다). 홈은 이력으로 남는다 — 같은 ID로 다시 설치하려면 `install --force`. 그 모듈의 실행이 돌고 있으면 거절한다. Leader·등록 담당 자신은 뺄 수 없다. 관찰 기록에 `module.uninstalled`(누가·승인 티켓·취소한 티켓) |
| **엔진 재시작 요청** | `restart(reason?)` (`tf restart [이유]`) · 사람은 `taskforce restart <project> [--reason ..]` | 등록 담당·그 층 Leader·사람만(issue #33). 요청한 실행은 기다리지 않고 끝내면 된다. 엔진은 새 실행을 시작하지 않고(티켓은 쌓인다) 지금 도는 oneshot 실행이 모두 끝나면 daemon을 정리하고 같은 명령으로 다시 뜬다(`os.execv`, 감시자 없이도 동작). 관찰 기록에 `engine.restart_requested`(누가·왜) → `engine.restarting` → `engine.started` |
| **쌓인 규칙** | `rules(module?)` · `tf rules [module]` · 사람은 `taskforce rules <project> [module]` | 부른 모듈 기준으로 위에서부터 쌓은 규칙(issue #54, 아래 2-2절): 이어받은 규칙 → 이 층 `rules.md` → 내 R&R(등록본) → 내 규칙 → 내 목표. 돌려주는 값: `items`(항목마다 `priority`·`kind`·`source`·`editable`·`text`) · `text`(쌓은 전문) · `inheritable`(목표 뺀 것 — 안쪽 층에 이어 줄 몫) · `goals`. 다른 모듈 기준(`module`)은 Leader·AU만. 읽기만 가능 |
| **R&R** | `charter(module?, pack?)` · `tf charter [module] [--pack <팩>]` · `update_charter(module, approval)` · `tf update-charter <module> --approval <T>` · 사람은 `taskforce charter <project> [module] [--pack <팩>] [--apply]` | `charter`는 등록본과 홈의 `CHARTER.md`, 각각의 sha256을 보여 준다. `pack`을 주면 팩의 `CHARTER.md`(install·upgrade가 등록할 것)와 `pack_hash`도 보여 주고, `differs`는 팩과 등록본의 차이다(설치 전 모듈도 된다). 해시는 앞뒤 공백을 지운 텍스트의 sha256 — 승인 `body.charter`는 이 값의 앞 12자. `update_charter`는 등록 담당만 — 아래 2-2절의 승인을 기계적으로 확인하고 반영, `module.charter_updated`를 남긴다 |
| **홈** | 환경변수 `TF_HOME` | 영속 작업 공간. 안쪽 구조·git·격리는 모듈 몫 |
| **비밀** | 실행 시 환경변수로 주입 | 매니페스트 `run.secrets`에 선언한 이름만 |

## 7. 실행 규약

- **깨우는 조건**: inbox·backlog에 todo가 생김(timer 티켓 포함) 또는 기존 티켓의 블로커가 모두 풀림. `daemon` 모드는 상주하며 이벤트를 기다린다.
  - **알림(`fyi`)은 예외**(issue #258): 알림만 쌓였으면 깨우지 않는다. 다른 티켓으로 깨어난 실행이 `claim_fyi()`로 함께 가져간다.
    가장 오래된 알림이 엔진 설정 `fyi_wait`(기본 6시간)를 넘기면 그 알림 하나로 한 번 깨우고, 나머지는 그 실행이 함께 가져간다.
    알림 티켓도 보통 티켓처럼 주인이 `done`(확인만)·`drop`으로 닫는다.
- **실행 환경**: 플랫폼이 `command`를 실행하며 넘기는 것 — `TF_ADDR`(내 주소) · `TF_TOKEN`(이번 실행 토큰) · `TF_API`(티켓 API 위치) · `TF_HOME` · `TF_RUN` · `TF_NODE`(이 층의 노드 ID `<인스턴스>:<층 경로>`, issue #78) · 선언한 비밀.
  모듈 안에서 하위 tf를 띄우면 그 엔진이 `TF_NODE`를 부모로 삼아 노드 목록에 스스로 오른다 — 모듈은 이 값을 그대로 두기만 하면 된다.
- **종료**: 종료 코드로만 판단한다(엔진은 이유를 보지 않는다, T-0069). 실패하면 잡고 있던 티켓마다 스레드에 `error` 항목(종료 코드·실패 종류·에러 메시지)이 붙는다.

  | 종료 코드 | 뜻 | 엔진이 하는 일 |
  |---|---|---|
  | 0 | 정상 | 아직 doing인 티켓은 그냥 내려놓는다(todo) |
  | **75** | **일시적인 환경 실패**(사용량 한도·인증·네트워크 — 일 자체 문제가 아님. 유닉스 `EX_TEMPFAIL`, issue #48) | 잡고 있던 티켓을 todo로 돌리고 **실패로 세지 않는다**. 그 모듈을 잠시 쉬게 한다(아래) |
  | 그 밖 | 실패 | 잡고 있던 티켓은 실패 1회로 세고 todo로, 2회째면 dropped + 그 층 Leader에 incident 티켓 |

  - **쉬기(75)**: 1분 → 2분 → 4분 … 최대 30분(엔진 설정 `tempfail_backoff_max`). 실행 요약에 `retry_after`(초)가 있으면 그 시간. 정상(0)으로 한 번 끝나면 처음부터 센다.
    쉬는 동안 그 모듈은 깨우지 않는다(티켓·타이머 티켓은 쌓인다). 연속 실패 멈춤(D12)에도 세지 않는다.
    **사전 확인은 예외**(issue #464): 에이전트 모듈의 `agent.toml` `[gates]`에 있는 종류의 티켓은 쉬는 동안에도 게이트만 돌린다(claude 없음, 동시 실행 자리·순서는 그대로).
    0으로 끝나면 done, 아니면 todo로 돌아가 쉼이 끝난 뒤 평소대로 처리한다. 블로커가 풀렸거나 note로 깨운 티켓은 빼고, 쉼 한 번에 티켓마다 한 번만.
    이 실행은 쉼을 끝내거나 늘리지 않고 실패로 세지 않는다.
    관찰 기록에 `module.backoff`(모듈·몇 번째·초·다시 시도 시각·실패 종류), 쉼이 끝나면 `module.backoff_ended`(쉼 한 번이 끝났다는 뜻이지 회복이 아니다. 몇 번째는 실패 종류와 상관없이 75마다 오른다 — ENGINE 6-2절). 티켓 스레드의 `error` 항목에 다시 시도 시각이 붙는다. `dir`에는 쉬는 동안 `backoff_until`·`backoff_attempt`.
- **선택 요약**: stdout 마지막 줄에 `{"handled":[...], "note":"..."}`를 내면 실행 기록에 남는다. 실패했으면 `"failure"`(실패 종류)·`"error"`(메시지)를 실을 수 있고, 엔진은 판단 없이 스레드와 `run.ended`에 옮긴다(DATA 4절). 없으면 메시지는 stderr 끝부분으로 채운다.
- **동시 실행**: 기본 1개. 매니페스트 `[run] concurrency = N`(1 이상 정수)으로 늘릴 수 있다(안쪽 충돌 관리는 모듈 몫, issue #52 — 2 이상이면 공용 자원 충돌 대안을 MODULE.md에 적어 둔다, issue #156).
  - 엔진은 그 모듈의 꺼낼 티켓이 아직 티켓을 쥐지 않은 실행보다 많을 때만 실행을 하나 더 띄운다 — 일 없는 실행을 만들지 않는다. 층 전체 프로세스 상한(엔진 설정 `max_concurrency`)과 기기 전체 Claude 세션 상한(ENGINE 6절)이 먼저다. 빈 칸은 모듈 사이에서 우선순위 → 오래 기다린 순으로 나눈다(issue #247).
  - 여러 실행이 같은 티켓을 잡지 않게 `claim()`(= next + take를 한 번에)으로 꺼낸다. SDK는 이것을 쓴다.
  - `daemon` 모드는 1만 된다(한 실행이 상주하며 안에서 나눠 처리). 2 이상이면 매니페스트 오류.
  - `directory()`에 모듈마다 `concurrency`가 보인다. 재시작 요청(6절)은 실행 수와 상관없이 도는 oneshot 실행이 모두 끝난 뒤 한 번 다시 뜬다.
- **시간 상한**: 선언했을 때만 — `timeout` 초과 시 종료 → 실패와 같게 처리. 선언하지 않으면 플랫폼은 길이를 문제 삼지 않는다(4-1).

## 8. 재귀 — 모듈 안에 플랫폼을 다시 띄우기

```
바깥 층                          모듈 M3 (홈 안에서 런타임을 다시 띄움)
──────────                      ─────────────────────────────────────────
/Leader ──send(M3, pain)──▶  M3 inbox ═══ 연결 ═══▶ 안쪽 /Leader inbox (M3의 리더)
                                                  │ 안쪽 /a·/b에 분배, 안쪽 AU가 안쪽 감사
/Leader inbox ◀──decision── M3 (@up)  ◀═══ 연결 ═══  안쪽 /Leader escalate(...)
```

- 안쪽 런타임은 **같은 플랫폼 코드**(SDK로 제공)이고, 바깥과는 **M3의 토큰 하나로만** 연결된다.

**층마다 독립된 티켓 프로젝트다.**

| | 각 층이 따로 가진다 | 바깥 층이 주는 것 |
|---|---|---|
| 내용 | 티켓 저장소 · ID 공간 · 큐 · 보드 · 이벤트 기록 · Leader · AU · 위임 범위 · 모듈 목록 | **홈**(안쪽 프로젝트 데이터가 여기 산다) · **토큰**(바깥과의 유일한 연결) · **timer tick**(안쪽 하트비트의 원천) · 첨부 |
| 보이는 범위 | 자기 층만. 바깥 티켓도 안쪽 티켓도 직접 보지 않는다 | 바깥은 M3 경계(바깥 티켓의 상태·실행 기록)만 본다 |

- 층을 넘는 것은 **연결부가 만드는 거울 티켓**뿐이다 — 아래로는 바깥 T → 안쪽 T′, 위로는 안쪽 U(`@up`) → 바깥 D. 블로커·완료는 각 층 안에서 거울 티켓으로 처리된다.
- 그래서 안쪽 프로젝트를 통째로 바꾸거나(다른 구조·다른 코드) 없애도 바깥은 영향받지 않는다 — 계약(인터페이스)만 지키면 된다.

### 8-1. 받은 티켓은 언제·누가 끝내나 — 바깥 티켓은 안쪽 티켓의 거울

**원칙: 티켓을 끝낼 수 있는 건 그 티켓의 주인뿐이다.** 바깥에서 주인은 M3이고, M3 안에서 M3를 대표하는 것은 **안쪽 Leader**다. 그래서 바깥 티켓의 완료는 안쪽 Leader가 결정한다.

```
바깥 T(to M3) 도착 → 연결부가 안쪽 Leader inbox에 거울 T′ 생성 (우선순위·title·body·data·첨부·trace 그대로)
안쪽 Leader가 T′를 꺼냄 → 직접 처리하거나, 하위 모듈에 t1·t2를 던지고 T′의 블로커로 건다 (3-1 규칙 그대로)
t1·t2 종료 → T′ 블로커 해소(결과가 T′ log에) → 안쪽 Leader가 T′를 다시 꺼내 결과를 합쳐 done
T′ done → 연결부가 T를 done (결과·첨부 그대로) → 바깥에서 T를 블로커로 건 티켓들이 풀림
```

| 연결부 규칙 | 내용 |
|---|---|
| 상태는 거울 | T′가 todo·doing·done·dropped면 T도 같다. 바깥은 T의 상태만 보고 t1·t2는 보지 않는다. 멈춤은 바깥에서 안으로 — T가 paused면 T′도, T가 다시 진행되면 고친 글을 옮겨 T′도(4-3) |
| 생존 신호 | 안쪽 런타임이 돌고 있는 동안 연결부가 바깥에 생존 신호를 보낸다. 안쪽이 멈추면 신호가 끊겨 바깥 규칙(실패 1회 → 2회째 incident)이 걸린다 |
| 바깥 쪽 사건은 안으로 | 바깥에서 T가 취소되면 연결부가 T′를 취소한다. T의 기한 초과도 T′ log에 그대로 전달된다 — 정리는 안쪽 Leader 몫 |
| 우선순위 | 바깥 에이징으로 T가 올라가면 T′도 올라간다. 안쪽 순서는 안쪽 Leader가 정한다 |
| 막히면 위로 | 안쪽 Leader가 위임 밖 결정을 만나면 `escalate(blocks=T′)` → 연결부가 안쪽에 거울 U, 바깥에 M3가 보낸 decision D를 만든다. D가 끝나면 U가 끝나고 T′의 블로커가 풀린다 |
| 실행 형태 | 안쪽 하트비트는 바깥 **timer tick 구독**으로 구동한다 — oneshot으로도 되고, 원하면 daemon으로 상주 |

- 안쪽 플랫폼이 **없는** 모듈은 단순하다 — 모듈 프로그램이 T를 take하고 done한다. 바깥에서 보면 두 경우가 구별되지 않는다.
- 안쪽 `@up` = 바깥에서 M3가 보낸 `decision`. 사람에게 가는 길도 이것뿐이다 — 층마다 `@up`을 타고 올라가 최상위의 `@up`이 사람에게 닿는다.
- 안쪽 이벤트 로그는 안쪽에만 있다. 바깥 층은 M3 경계의 이벤트(티켓 전이·실행)만 본다. 바깥에 알릴 것은 M3가 `report`로 올린다.
- `trace`는 층을 넘어 이어지므로, 사람이 받은 결정이 어느 층 어디서 시작됐는지 추적할 수 있다.

## 9. 관찰과 감사의 근거

| 층의 플랫폼이 남기는 것 | 그 층의 AU가 보는 것 |
|---|---|
| 티켓 전이 이벤트(누가·언제·무엇을), 실행 기록(시작·종료·코드·시간), 첨부 메타데이터, 생존 신호 끊김·기한 초과·에이징 | 위 이벤트 + 각 모듈의 매니페스트 + 모듈이 낸 report. **모듈 내부·안쪽 층은 보지 않는다** |

관찰 기록(`observe` · 흐름 지표 `--stats` · 사용량 `--usage`)을 읽을 수 있는 주체는 그 층의 Leader·AU·AR·사람(`@outer`)이다.
AR은 설계(모듈 신설·분할, 동시 실행 수 조정)의 근거로 읽기만 한다 — 구독·로그·다른 모듈 규칙 보기는 여전히 Leader·AU 몫이다(issue #396).
역할 주소는 `config.toml`의 `leader`·`auditor`·`architect`·`librarian`(ST — 티켓 읽기만, 5절 `get`) 키로 정한다(빈 값이면 그 역할이 없다).

## 10. 호환성

- 매니페스트의 `interface = "taskforce/1"`. 같은 메이저 안에서는 필드 추가만 허용.
- 인터페이스 변경 = 구조 변경 → AR 설계 · AU 검토 · 사람 승인.
- 각 모듈의 kind 스키마는 그 모듈이 버전 관리. 깨지는 변경은 새 kind 이름으로.

## 11. 예시 — 층 2에서 시작한 결정이 사람에게 닿기까지

층 0에 M3이 있고, M3 안(층 1)에 `/a`가 있고, `/a` 안(층 2)에 `/x`가 있다고 하면:

```
층2 /x: 티켓 A를 하다 판단 불가 → send(층2 /Leader, decision, blocks=A)   = D2     trace=X
층2 /Leader(= /a의 리더): D2가 위임 밖 → escalate(blocks=D2) ⇒ 층1에서는 /a가 보낸 decision D1
층1 /Leader(= M3의 리더): D1이 위임 밖 → escalate(blocks=D1) ⇒ 층0에서는 /M3이 보낸 decision D0
층0 /Leader: D0가 위임 밖 → escalate(추천+근거, blocks=D0) ⇒ 최상위의 @up = 사람에게  = H
사람: H done(결정) ⇒ D0 블로커 해소(결과가 D0 log에) → 층0 Leader가 D0 done
   ⇒ D1 블로커 해소 → 층1 Leader가 D1 done ⇒ D2 블로커 해소 → 층2 Leader가 D2 done ⇒ A 블로커 해소 → /x가 A 재개
(회신 티켓은 한 장도 생기지 않는다 — 층마다 "받은 티켓의 블로커가 풀릴" 뿐)
```
각 층의 Leader는 자기 위임 범위 안이면 그 자리에서 결정하고 그 요청을 done 한다 — 끝까지 올라가지 않는다.
