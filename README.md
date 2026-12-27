# tf (taskforce)

범용 자가개선 멀티에이전트 **라이브러리** — 엔진(모듈 인터페이스 `taskforce/1`을 집행, 판단하지 않음) · SDK · 코어 모듈 팩(`taskforce/packs/`) · 설계 문서(`docs/`).
tf를 개선하는 인스턴스 **tftf**(`~/workspace/tftf`)가 이 레포의 issue를 5분마다 감시해 PR·자동 머지로 고친다(T-0101). 레포 지도와 일하는 법은 `CLAUDE.md`.

## 구성 (ENGINE.md 2절)

| 파일 | 구성요소 |
|---|---|
| `taskforce/store.py` | ① 티켓 저장소(SQLite, DATA.md 2절 테이블) |
| `taskforce/server.py` | ② 티켓 API(로컬 HTTP · 유닉스 소켓) + 하트비트 루프 |
| `taskforce/core.py` | ③ 검사기 · ④ 전이기 · ⑤ 레지스트리 · ⑦ 시간 사건 · ⑧ 첨부 · ⑨ 관찰 기록 |
| `taskforce/runner.py` | ⑥ 실행기(oneshot) — 토큰·환경변수 주입, 종료 처리, 실패 규칙 |
| `taskforce/manifest.py` · `schema.py` | module.toml 읽기 · data 검증(JSON Schema 부분집합) |
| `taskforce/client.py` · `cli.py` | 모듈용 클라이언트 · CLI `taskforce` / `tf` |
| `taskforce/dashboard.py` · `humanboard.py` | 사람 창구 — 티켓 대시보드(로컬 웹) · 사람의 답 처리 규칙 |
| `taskforce/hub.py` | 대시보드 허브 — 로그인 + 여러 인스턴스의 대시보드를 한 주소에서 |
| `taskforce/sdk/claude.py` | (SDK) headless claude 러너 — 격리(`--setting-sources ""` 등), 멈춤 감지, 사용량 수집 |
| `taskforce/sdk/agent_module.py` | (SDK) claude 에이전트 모듈 템플릿 — `command = [python, "-m", "taskforce.sdk.agent_module"]`, 역할은 모듈 루트 `MODULE.md` |
| `taskforce/bridge.py` | 연결부 — 안쪽 층을 품은 daemon 모듈의 진입점(`python -m taskforce.bridge`, 설정은 모듈 루트의 `inner.toml`) |

## 설치

인스턴스는 레포를 클론하지 않고 자기 가상환경(venv)에 tf를 **설치**해서 쓴다. 레포가 private이라 PyPI 대신 GitHub에서 바로 설치한다.
SDK(`taskforce.sdk`)와 코어 모듈 팩(`taskforce/packs/`)이 함께 설치된다.

```bash
python3 -m venv <인스턴스>/.venv
<인스턴스>/.venv/bin/pip install "git+ssh://git@github.com/vulpeszerda/taskforce-engine.git@main"     # main을 따라감
<인스턴스>/.venv/bin/pip install "git+ssh://git@github.com/vulpeszerda/taskforce-engine.git@v0.2.0"   # 또는 버전(태그) 고정
<인스턴스>/.venv/bin/pip install --force-reinstall --no-deps "git+ssh://git@github.com/vulpeszerda/taskforce-engine.git@main"  # 갱신
```

엔진은 venv의 `taskforce`로 띄운다(`<인스턴스>/.venv/bin/taskforce run …`). 실행기는 모듈을 띄울 때 엔진 파이썬의 `bin`을 `PATH` 맨 앞에 넣으므로,
모듈의 `python3 -m taskforce.sdk.agent_module`·`tf`도 같은 venv를 쓴다. 개발할 때는 레포에서 `pip install -e .`.

**스스로 업그레이드**(issue #120·#122): `taskforce run`으로 뜬 엔진은 `config.toml`의 `[upgrade] cron`(없으면 5분마다) 주기로
설치본과 따라가는 곳(위 `@main`)의 커밋을 비교해, 새 버전이면 다시 설치 → 설치본 확인 → 도는 실행이 끝나면 재시작한다.
재시작을 기다리는 동안 처음 30분은 새 실행을 계속 띄우고 층이 빈 순간에 다시 뜬다. 30분이 지나면 새 실행을 멈추고 도는 실행이 끝나기를 기다린다(issue #227, `tf restart`는 바로 멈춘다).
다시 뜨기 직전에 tickets.db 사본(`backups/pre-upgrade-*`)을 뜨고 새 설치본으로 엔진 열기·board 읽기를 시험한다.
어느 단계든 실패하면 이전 커밋으로 다시 설치하고(새 엔진이 DB를 옮겼으면 사본 복원) 이전 버전으로 뜬 뒤 Leader에 incident를 보낸다.
관찰 기록은 `engine.upgraded`·`engine.upgrade_failed`. 새 버전으로 다시 뜨면 엔진이 Leader에 incident(`data.kind = "upgraded"`) 하나를 보낸다 —
커밋 목록·바뀐 코어 팩 파일·인스턴스가 이행할 일(레포 `MIGRATIONS.md`에 새로 더해진 항목, issue #209). 이행이 필요한 변경을 머지할 때는 `MIGRATIONS.md`에 한 줄 더한다.
바뀐 코어 팩 파일도 이행할 일도 없으면 티켓 없이 `engine.upgraded`(커밋 목록 `commits`, `notified: false`)만 남긴다(issue #231).
바뀐 팩 파일을 엔진이 모두 홈에 반영했고 이행할 일이 없어도 같다(issue #419).
엔진을 거치지 않고 설치된 변경(손으로 다시 설치)은 DV가 하루 한 번 `tf engine-upgrade --check`로 보고 Leader에 알린다.
사람이 손으로 하려면 `taskforce upgrade <프로젝트> [--check]`. tickets.db 마이그레이션은 엔진이 뜰 때 스키마 버전을 보고
`.taskforce/backups/pre-migrate-*`에 사본을 뜬 뒤 한 번씩 돌린다 — 실패하거나 DB가 엔진보다 새것이면 엔진이 뜨지 않는다.

## 쓰기

```bash
taskforce init <project> [--profile full|worker]  # <project>/.taskforce/ 생성 — worker는 역할(Leader·AU·DV)을 비운 층(ENGINE 9-1절)
taskforce install <project> Leader                # 코어 팩은 이름만으로(Leader·AU·AR·DV·ST·LN, 선택으로 검수 RV), 다른 팩은 경로로
taskforce register <project> modules/Leader/module.toml
taskforce run <project>                           # 엔진 시작(한 층 = 프로세스 하나)
taskforce ticket send <project> "시장 조사해줘"     # 바깥(사람) → Leader (directive)
taskforce ticket inbox <project>                   # 최상위 @up이 바깥에 보낸 것
taskforce ticket answer <project> T-000012 "채택"   # 답하면 기다리던 티켓의 블로커가 풀림
taskforce ticket apply <project> answers.txt       # '- UP-12 | 채택 | 코멘트' 줄들을 한 번에 처리(--attach UP-12:그림.png로 그 답에 첨부)
taskforce module pause <project> <module>          # 모듈 멈추기(다시 켜기는 resume)
taskforce dashboard <project> [--port 8787]       # 티켓 대시보드 — http://127.0.0.1:8787/
taskforce hub serve [--port 8700]                 # 대시보드 허브 — 로그인 + 여러 인스턴스를 한 주소에서
taskforce nodes [--all] [--tree]                  # 이 기계에서 도는 tf 노드(루트·안쪽 층) — 트리로
```

### 티켓 = 제목 + 마크다운 본문 + 기계용 값 (issue #105)

티켓은 사람(대시보드·moonlet 같은 사람 창구)과 모듈이 함께 읽는 글이다. 그래서 읽을 글과 기계가 쓰는 값을 나눈다.

| 필드 | 무엇 | 엔진이 보는 것 |
|---|---|---|
| `title` | 한 줄 요약(무엇을, 왜) | 필수 · 줄바꿈 없음 · 80자까지 |
| `body` | 마크다운 본문(배경·할 일·근거) | 필수 · 비어 있으면 안 됨 |
| `data` | 기계가 읽는 JSON(번호·해시·옵션) | 받는 쪽 kind 스키마로 검사 |
| `result` | 끝낼 때 쓰는 마크다운, 첫 줄은 한 문장 요약 | — |

```bash
tf send /DV engine-fix --title "issue #94 고치기 — --refs 반복이 사라짐" --body-file note.md --data '{"issue": 94}'
echo "## 배경 …" | tf send /Leader report --title "오늘 한 일" --body-file -
tf done DV-7 --result-file result.md
```

엔진은 형식만 보고 글의 내용은 판단하지 않는다. `title`·`body` 없이 JSON만 보내는 옛 호출(`tf send <to> <kind> '<JSON>'`)은
그 JSON을 `data`로 받고 제목·본문을 data에서 채운다. 이전에 만든 티켓도 엔진이 처음 열 때 같은 규칙으로 옮긴다.

### 노드 트리 (issue #78)

모듈은 자기 안에 하위 tf(안쪽 층)를 띄울 수 있다. 엔진은 모듈 안을 모른다(블랙박스). 그래서 부모가 자식을 찾지 않고, **자식이 스스로 부모를 알린다**.

```mermaid
flowchart TD
  R["tftf:/ (루트 엔진)"] -- "모듈 실행 때 TF_NODE=tftf:/" --> M["모듈 DV"]
  M -- "안에서 taskforce init/run" --> I["tftf:/DV (안쪽 엔진)"]
  R & I -- "뜰 때 스스로 등록·30초마다 생존 시각" --> N[("~/.config/taskforce/nodes.toml")]
  N --> H["taskforce nodes · 대시보드 안쪽 보기 · 허브 카드"]
```

- **노드 ID** = `<인스턴스>:<층 경로>`(예: `tftf:/`, `tftf:/DV`). 인스턴스 이름은 `config.toml`의 `instance`(init 기본값: 폴더 이름, 안쪽 층은 부모의 것을 물려받음). 같은 이름이 **티켓 ID 접두어**로도 쓰인다(`tftf.LEADER-646`, issue #326) — 조회는 접두어 없는 줄임도 받는다.
- 실행기는 모듈을 띄울 때 그 층의 노드 ID를 `TF_NODE`로 넘긴다. 그 안에서 `taskforce init`하면 `config.toml`에 `parent`로 적힌다.
- **모든** `taskforce run`이 뜰 때 노드 목록에 자기를 올리고(부모가 없으면 루트), 하트비트마다 생존 시각만 고치고, 끝날 때 "멈춤"으로 표시한다. 부모 엔진은 자식 정보를 저장하지 않는다.
- 지금 도는 노드 = 멈춤 표시가 없고, 마지막 생존이 하트비트 3번 이내이고, pid가 살아 있는 것. 오래된 항목은 지우지 않고 흐리게 보인다.
- 대시보드 맨 아래 "안쪽 층" — 자식 층을 눌러 그 층의 보드·티켓을 **읽기 전용**으로 본다(경로 `tftf:/ › DV`, 여러 겹이면 계속). 안쪽에서 사람 판단이 필요한 일은 이미 `@up`으로 이 층까지 올라온다.
- 같은 기계의 목록 파일만 본다(`TASKFORCE_NODES`로 경로를 바꿈). 다른 컴퓨터의 tf는 묶지 않는다.

### 대시보드 (issue #39)

`taskforce dashboard <project>`는 사람이 필요할 때 띄우는 로컬 웹 화면이다(엔진 하트비트가 띄우지 않는다). 사람용 티켓 처리 창구로,
옛 정적 HTML 결정 보드(`human board`)를 대신한다. 엔진(`taskforce run`)과 따로 떠도 같은 `tickets.db`를 본다.

| 화면 | 할 수 있는 것 |
|---|---|
| 사람 inbox | Leader·AU가 올린 결정(`decision`)·보고(`report`)에 답한다 — 결정은 채택·수정 채택·기각·보류, 보고는 확인 + 코멘트. 답하면 기다리던 티켓의 블로커가 풀린다(`ticket apply`와 같은 규칙, 보류는 코멘트만 남김) |
| 새 지시 | Leader에게 `directive`를 보낸다(참고 티켓·우선순위 선택) |
| 보드 | 모듈마다 한 줄, 열은 할 일(todo)·하는 중(doing)·막힘(블로커가 남은 todo)·끝남(최근 5개). doing 티켓은 `progress` 한 줄이 3초마다 갱신된다. 모듈 멈춤·재개 버튼 |
| 내가 보낸 지시 | 상태·결과를 보고, 끝나지 않은 지시를 취소한다(doing이면 취소 요청만 남김) |
| 티켓 상세 | 티켓을 누르면 큰 제목, 마크다운으로 그린 본문·결과, 접어 둔 data, 블로커·참고·진행 스레드(모듈·엔진·사람이 이어 쓴 글, 실행 에러는 빨간 줄)·이력(log). 스레드에 사람이 글을 남길 수 있다 |

- 기본은 `127.0.0.1`에만 연다. 바깥(휴대폰 등)에서 쓰려면 아래 대시보드 허브를 앞에 둔다.
- 모든 처리는 사람(`@outer`) 이름으로 엔진 규칙을 그대로 거친다. 처리 요청(POST)은 전용 헤더와 JSON 본문을 요구하고 Host를 확인한다 — 다른 웹사이트가 브라우저를 통해 몰래 보내는 요청을 막는다.
- 휴대폰(폭 640px 이하)에서는 표 대신 카드 목록, 티켓 상세는 전체 화면, 버튼은 44px 이상. 사람 inbox와 "지금 하는 중"(progress 한 줄)이 맨 위에 있다.
- 바뀐 것은 실시간 구독(`GET /api/events`, issue #45 롱 폴링)으로 바로 다시 그린다.
- 하위 경로: `--base-path /tftf`(또는 앞단이 주는 `X-Forwarded-Prefix`)면 화면의 API 주소가 그 아래에 붙는다. 허용 Host는 `--allow-host tf.example.com`으로 더한다.
- 외부 의존 없이 파이썬 표준 라이브러리 + 정적 HTML/JS 한 장(`taskforce/dashboard.py`). JSON API는 그 파일 머리 주석 참고.

### 대시보드 허브 (issue #49)

인스턴스(tf를 쓰는 프로젝트)마다 대시보드가 따로 뜬다. 허브는 그 대시보드들을 **한 주소에서, 로그인해서** 쓰게 해 주는 작은 웹 서버다.
허브는 로그인·인스턴스 목록·요청 전달만 한다. 인스턴스마다 tf 버전이 다를 수 있어서 DB를 직접 열지 않는다.

```mermaid
flowchart LR
  P[휴대폰·PC 브라우저] -->|https| CF[터널·도메인 — tf 밖]
  CF --> H["taskforce hub :8700<br/>로그인 · 인스턴스 목록 · 전달"]
  H -->|/tftf/...| D1["taskforce dashboard :8787"]
  H -->|/biz-wiz/...| D2["taskforce dashboard :8788"]
```

```sh
taskforce dashboard ~/workspace/tftf --port 8787 &        # 인스턴스마다 자기 tf로 대시보드를 띄운다
taskforce dashboard ~/workspace/biz-wiz --port 8788 &
taskforce hub passwd                                      # 로그인 비밀번호(설정 파일에는 해시만)
taskforce hub add tftf --url http://127.0.0.1:8787        # 인스턴스 등록 · remove <이름> · list
taskforce hub add biz-wiz --url http://127.0.0.1:8788
taskforce hub serve                                       # http://127.0.0.1:8700/
```

- 설정 파일: `~/.config/taskforce/hub.toml`(권한 0600, `--config`나 `TASKFORCE_HUB_CONFIG`로 바꿈). 허브가 도는 중에 고쳐도 다음 요청부터 반영된다.
- `/` — 인스턴스 카드. 카드는 노드 목록에서 지금 도는 **루트 tf**와 그 안쪽 층 트리다(issue #78). `hub add`로 등록한 이름이 루트의 인스턴스 이름과 같으면 그 카드에 대시보드 주소가 붙는다(살아 있는지, 사람 대기 UP 수, 처리 중 수). 주소가 없는 루트는 등록 방법을, 루트가 없는 등록은 예전처럼 보여 준다. `/<이름>/` — 그 인스턴스 대시보드(실시간 구독까지 전달).
- **로그인 없이는 아무것도 열리지 않는다.** 세션 쿠키는 HttpOnly·SameSite=Strict(https면 Secure), 처리 요청(POST)에는 CSRF 토큰이 필요하고,
  로그인 실패가 반복되면 10분 막는다. 세션은 메모리에만 있어서 허브를 다시 띄우면 다시 로그인한다.
- 비밀번호가 없으면 허브는 `127.0.0.1`에서만 뜬다. 로그인 수단이 하나도 없으면 뜨지 않는다.
- 허브를 거친 처리는 그 인스턴스에서 사람(`@outer`)의 처리로 기록되고, 티켓 진행 스레드와 관찰 기록(`human.via_hub`)에 "허브 경유"가 남는다.

**바깥에 여는 법(예: Cloudflare Tunnel)** — 허브는 `127.0.0.1`에 둔 채, 같은 기계의 터널이 https 주소를 허브로 잇는다.

```sh
cloudflared tunnel create tf-hub
cloudflared tunnel route dns tf-hub tf.example.com
cloudflared tunnel run --url http://127.0.0.1:8700 tf-hub
```

- (선택) 앞에 Cloudflare Access를 두면 그 로그인 이메일로 허브 로그인을 대신할 수 있다: `taskforce hub cf-email add me@example.com`.
  허브는 이 헤더(`Cf-Access-Authenticated-User-Email`)를 **같은 기계(127.0.0.1)에서 온 요청일 때만** 믿는다 — 허브 포트를 바깥에 직접 열지 말 것.
- 터널·도메인 연결 자체는 tf 밖 운영 일이다.

### 다른 프로그램에서 tf 다루기 (issue #79)

자기 화면·로그인을 가진 다른 앱이 tf를 다룰 때는 대시보드 웹 서버를 띄우지 않고 **`taskforce` 명령만** 불러도 된다.
tf를 import하지 않으니 인스턴스마다 tf 버전이 달라도 된다 — 그 인스턴스의 `taskforce` 실행 파일을 부른다.
어느 파일인지는 노드 목록(`taskforce nodes`)의 항목 `cli`(그 엔진을 띄운 `taskforce`의 절대 경로)에 있다.

| 하고 싶은 일 | 명령 | 결과 |
|---|---|---|
| 보드(모듈별 티켓·진행 한 줄·사람 inbox) | `taskforce ticket board <인스턴스>` | 대시보드 `/api/board`와 같은 JSON |
| 요약(사람 대기·처리 중 수) | `taskforce ticket summary <인스턴스>` | `/api/summary`와 같은 JSON |
| 티켓 목록(페이지 · 더 보기) | `ticket list … [--to /M] [--status 상태…] [--before 커서] [--limit N]` | `{"tickets": [...], "next": 커서 \| null}` |
| 사람 inbox · 티켓 하나 | `ticket inbox …` · `ticket show … <id>` | JSON |
| 지시 보내기 · 취소 | `ticket send … <text> [--attach 파일]` · `ticket cancel … <id> [이유]` | `{"id": …}` · 취소된 티켓 |
| 멈추기 · 고치기 · 다시 진행 | `ticket pause … <id>` · `ticket edit … <id> [--title T] [--body MD]` · `ticket resume … <id>` — 하위 티켓까지 멈춤(INTERFACE 4-3) | 그 티켓(`paused_sub_tickets` 포함) |
| 답하기 · 스레드에 쓰기 | `ticket answer … <id> <결과> [--drop] [--attach 파일]` · `ticket note … <id> <text>` | JSON |
| 첨부 꺼내기 | `ticket attachment … <sha256:…>` | `{"ref", "name", "size", "mime", "path"}` — path는 읽기 전용 원본 |
| 모듈 멈춤·재개 | `taskforce module pause <인스턴스> <모듈>` · `module resume …` | JSON |
| 인스턴스 전체 멈춤·다시 켜기 | `taskforce instance pause <인스턴스> [--reason ..]` · `instance resume …` — 멈춘 동안 새 실행·타이머·자동 업그레이드 없음, 켜면 tf를 한 번 올린 뒤 재개(issue #448). 대시보드 `POST /api/instance_pause`·`instance_resume`, `nodes`의 state `paused` | JSON |
| 모듈 설정 보기 · backend·모델·effort 바꾸기 | `module show … <모듈>` · `module set-model … <모듈> [<model>] [--backend B] [--effort E]` · 층 전체 `module set-all … [--dry-run]` | JSON |
| 실시간 사건 | `taskforce watch <인스턴스> [--since-seq N]` | 한 줄에 JSON 하나씩 계속 |
| 상태 · 실행 로그 | `taskforce status <인스턴스>` · `taskforce logs <인스턴스> <R-…>` | JSON · 로그 전문 |

명령은 대상(`ticket`·`module`) 다음에 동작, 그다음 인스턴스를 쓴다(issue #387). 누가 한 일인지는 부른 곳으로 정해진다 — 모듈 실행 밖이면 바깥(`@outer`).
옛 `taskforce human <인스턴스> <명령>`(`tickets`는 `ticket list`, `module`은 `module show`)과 `taskforce pause|resume <인스턴스> <모듈>`은
새 명령의 별칭으로 남아 있고, 쓰면 stderr에 새 이름을 알린다. tf가 2버전 오른 뒤 없앤다.

- `ticket list`(issue #87)는 `updated_at` 최신순(같으면 id)으로 `--limit`건(기본 20, 최대 100)을 준다. 항목 모양은 `board`의 티켓과 같다.
  `--status`는 여러 개 가능하고 `open`(todo·doing)·`closed`(done·dropped·cancelled) 묶음도 된다.
  다음 페이지는 받은 `next`를 `--before`로 넘긴다 — 더 없으면 `next`가 `null`. 커서가 (updated_at, id) 기준이라 그 사이 새 티켓이 생겨도 겹치거나 빠지지 않는다.
- `--attach`(issue #143)는 모듈 `tf send --attach`와 같다 — 파일 경로는 내용 해시로 올리고, `sha256:<해시>`는 그대로 싣고, 없는 파일은 거절한다. 여러 번 줄 수 있다.
  `show`의 `attachments[]`에는 `hash`와 함께 `name`·`size`·`mime`이 온다.
- `ticket`·`module` 명령은 성공하면 stdout에 JSON 하나, 실패하면 **종료 코드 1**과 stderr에 `{"error": "…"}`(`module pause|resume`의 거절은 종료 2).
- `--via <이름> --user <누구>`를 주면 허브와 같은 방식으로 기록이 남는다 — 처리한 티켓 스레드에 "<이름> 경유로 처리", 관찰 기록 `human.via_hub`(via 필드에 이름). 누가 했는지를 바꾸지는 않는 기록용 메모다.

```sh
taskforce ticket send ~/workspace/tftf --via moonlet --user roy "시장 조사해 줘"
# {"id": "T-000321"}
taskforce ticket summary ~/workspace/tftf
# {"layer": "/", "now": 1793163908.1, "inbox": 2, "doing": 1}
taskforce ticket list ~/workspace/tftf --to /DV --status closed --limit 2
# {"tickets": [{"id": "DV-47", "from": "/EW", "to": "/DV", "status": "done", …}, {"id": "DV-46", …}], "next": "WzE3OTMx…"}
taskforce ticket list ~/workspace/tftf --to /DV --status closed --limit 2 --before WzE3OTMx…
# 이어서 다음 2건 — 마지막 페이지면 "next": null
taskforce ticket cancel ~/workspace/tftf T-999999
# (종료 코드 1, stderr) {"error": "T-999999 티켓이 없어요"}
```

모듈 안에서는 `tf next · take · done · send <to> <kind> <json> --blocks <id>` 등(환경변수 `TF_API`·`TF_TOKEN` 자동).
`curl --unix-socket`으로도 같은 API를 부를 수 있다 — 파이썬이 아닌 모듈도 된다(tests/test_flow.py의 bash 모듈).

## 진행 스레드 (issue #46)

티켓마다 글을 계속 이어 붙이는 기록이 있다. 한 줄 `progress`는 덮어쓰이지만, 스레드는 왜 그렇게 됐는지·중간에 무슨 일이 있었는지가 남는다.

```sh
tf note DV-12 "테스트 3개 실패 — 원인: 순번 초기화 누락
고친 뒤 다시 돌릴 예정"                                  # 모듈(그 티켓의 주인·보낸 쪽)
taskforce ticket note . DV-12 "급하지 않으니 천천히"       # 사람(대시보드 티켓 상세에서도)
tf show DV-12                                             # thread에 시간순으로
taskforce logs . R-000120                                 # 실행 로그 전문(stdout·stderr)
```

```
#1 @engine  system    /DV가 꺼냄(todo → doing) — 실행 R-000120 시작
#2 /DV      note      테스트 3개 실패 — 원인: 순번 초기화 누락 …
#3 @engine  error     실행 R-000120 실패 — 종료 코드 1 · 종류 other
                      AssertionError …
#4 @engine  system    실패 1회째 — 다시 todo로(2회 실패하면 포기 처리)
```
- 엔진이 실행 시작·끝, 상태 전이, 블로커, 기한, 실패를 자동으로 붙인다. 실패 종류(`quota`·`auth`·`network`·`stall`·`crash`·`other`)는 SDK가 나눈 것을 그대로 옮긴다.
- **환경 실패는 세지 않는다(issue #48)**: 사용량 한도·인증·네트워크(`quota`·`auth`·`network`)면 SDK가 종료 코드 **75**로 끝낸다.
  엔진은 티켓을 실패로 세지 않고 todo로 돌린 뒤, 그 모듈을 1분 → 2분 → 4분 … 최대 30분(`tempfail_backoff_max`) 쉬게 했다가 다시 깨운다.
  한도가 풀리는 시각을 알면(`retry_after`) 그때까지. 사건 `module.backoff`·`module.backoff_ended`를 훅에 걸면 한도 상황을 바로 알 수 있다.
  단 `module.backoff_ended`는 쉼 한 번이 끝났다는 뜻이지 회복이 아니다(회복을 아는 법은 `docs/ENGINE.md` 6-2절).
  직접 만든 모듈도 같은 규칙 — "잠깐 뒤 다시 하면 될 실패"는 `exit 75`.
- 이어 쓰기만 된다(고치기·지우기 없음). `note`·`error`는 `ticket.note` 사건으로 훅·`watch`에 나간다(작성자·종류·첫 줄만).
- claude 모듈은 다음 실행 때 스레드를 **골라서** 받아 앞선 실패와 메모를 이어 본다(issue #135, tests/test_thread.py).
  사람에게는 `tf show`·대시보드에 지금처럼 전체가 시간순으로 보인다.

  | 프롬프트 칸 | 들어가는 것 |
  |---|---|
  | `comments` | 요청 쪽(사람 `@outer`·보낸 쪽 모듈)의 `note` 전부 — "body를 보충·수정하는 지시"로 읽게 안내한다 |
  | `notes` | 주인이 쓴 `note` — 최근 것부터 전체 8000자까지(`agent.toml` `thread_notes_max` · `TF_THREAD_NOTES_MAX`), 넘친 것은 `notes_omitted`에 "앞의 n개 생략" |
  | `errors` | 앞선 실행이 시작된 뒤의 `error` |
  | (뺌) | `system`·`progress` — 같은 상태 변화가 `log`에 있다 |

## 테스트

```bash
PYTHONPATH=.:tests python3 -m unittest discover -s tests
TF_TEST_CLAUDE=1 PYTHONPATH=.:tests python3 -m unittest tests.test_claude_module   # 실제 claude 호출(구독 사용)
```

**격리 실측(2026-10-28)**: 옵션 없이 돌린 claude는 상위 폴더 CLAUDE.md의 지시를 따랐고, `--setting-sources "" --strict-mcp-config --disable-slash-commands`를 주면
상위 CLAUDE.md·사용자 전역 설정을 읽지 않았다. `--bare`는 구독 인증(OAuth)을 쓰지 못해 쓰지 않는다.

**스킬(issue #210·#229)**: 모듈 홈에 `skills/<이름>/SKILL.md`가 있으면 그 폴더를 가리키는 임시 플러그인(이름 `home`)을 `--plugin-dir`로 올리고
`Skill` 도구를 더한다(`--disable-slash-commands`는 뺀다). 스킬 이름은 `home:<이름>`이 된다. `--setting-sources ""`는 그대로라
상위·홈의 CLAUDE.md·rules·설정은 읽지 않는다. project 소스를 켜는 길은 상위 폴더의 `.claude/skills`까지 섞여서 쓰지 않는다(2026-10-31 실측).
`.claude/skills`가 아닌 것은 `.claude/` 아래가 Claude Code 보호 경로라 모듈 실행이 스스로 쓸 수 없어서다(issue #229).
스킬이 없으면 예전과 같다. 홈 스킬만 켜지고 나머지는 안 섞이는지는 `TF_TEST_CLAUDE=1 PYTHONPATH=.:tests python3 -m unittest tests.test_skills -v`로 확인한다.

## 모듈 홈 = 모듈 디렉터리

`taskforce install <project> <pack>`(경로 또는 코어 팩 이름)이 팩(원본 틀)을 `.taskforce/homes/<ID>/`로 복사해 홈을 만든다 — 홈은 프로젝트 버전 관리 밖(`.gitignore`).
홈 = 모듈 디렉터리(코드·매니페스트·역할·작업 파일·안쪽 층 `inner/`). 모듈이 이력을 원하면 홈 안에서 자기 git을 쓴다.
엔진은 깨울 때마다 홈의 `module.toml`을 다시 읽는다 — **내부(`run`·`timers`)는 바로 반영**, **계약(`accepts`·`secrets`)은 등록값 유지**
(바뀌었으면 Leader에 incident). 계약 반영은 등록 담당(DV)이 `update_contract`로 — 받는 종류 **추가·스키마의 형식 변경은 Leader 승인**,
**받는 종류 빼기·secrets는 사람 승인**이 필요하고 엔진이 승인 티켓(done 된 decision, data.module)을 기계적으로 확인한다.
새 모듈 설치(`install` API)는 사람 승인 필요. 그래서 모듈이 자기 실행 방식·내부 구조(중첩 포함)를 다시 등록 없이 스스로 바꿀 수 있다
(tests/test_self_restructure.py).

## 규칙 체계 — 층 규칙 · R&R · 모듈 규칙 · 목표

모듈을 움직이는 기준은 넷이고 **위에서부터 겹쳐 쌓인다** — 위가 우선, 아래는 위를 더 엄격하게만 할 수 있다(INTERFACE 2-2절).

| 우선 | 무엇 | 파일 | 누가 고치나 |
|---|---|---|---|
| 1 | 층 규칙(+ 바깥에서 이어받은 것) | `.taskforce/rules.md` | 그 층의 바깥(층 0은 사람) |
| 2 | 모듈 R&R(미션·책임·결정권·금지) | 홈의 `CHARTER.md` | 모듈은 못 고침 — 그 층 Leader 승인 뒤 DV가 `tf update-charter` |
| 3 | 모듈 규칙 | 홈의 `RULES.md` | 모듈 자신 |
| 4 | 모듈 목표 | 홈의 `GOALS.md` | 모듈 자신(R&R 범위 안) |
| — | 플레이북(일하는 절차) | 홈의 `MODULE.md` | 모듈 자신 |

- `tf rules`(사람은 `taskforce rules <project> [module]`)가 그 모듈 기준으로 쌓은 결과를 출처·우선순위와 함께 준다. claude 모듈은 SDK가 실행마다 이것을 플레이북보다 앞에 넣는다.
- R&R은 설치 때 엔진에 등록본으로 저장된다. 홈에서 고쳐도 등록본을 쓰고 Leader에 incident가 간다. 승인(`decision`의 `data.module`·`data.charter` = sha256 앞 12자, Leader 자신은 사람 승인) 뒤 반영되면 사건 `module.charter_updated` — Leader가 사람 보고에 반드시 넣는다.
- 규칙·목표가 바뀌면 사건 `module.rules_changed`·`module.goals_changed`가 남는다.
- 안쪽 층이 있으면 연결부가 바깥 규칙 + 그 모듈의 R&R·규칙을 `rules.inherited.md`로, 목표를 안쪽 Leader의 기본 목표(`goals.inherited.md`)로 내려 준다.
- 엔진은 쌓아서 전달만 하고, 충돌은 AU가 감사에서 본다(tests/test_rules.py · tests/test_charter.py).
- **티켓 글쓰기 기준**(issue #106, `taskforce/writing.py`): title = 한 문장 요약, body = 배경 → 내용(마크다운), 확인용 값은 `data`나 body 끝 `## 확인`.
  claude 모듈은 SDK가 층 규칙이 없어도 실행마다 넣는다. `taskforce init`은 같은 내용으로 층 규칙 틀(`rules.md`)을 만든다 — 인스턴스가 고쳐 쓴다.

## 정기 일정

`[[timers]]`마다 `every = "1d"`(간격) 또는 `cron = "0 9 * * MON"`(5필드: 분 시 일 월 요일) 중 하나를 쓴다.
cron은 **엔진이 도는 머신의 지역 시각** 기준이고, 범위·목록·간격(`*/15`, `9-18/3`)·월·요일 이름(`JAN`, `MON-FRI`)을 받는다.
일과 요일을 둘 다 제한하면 표준 cron처럼 둘 중 하나만 맞아도 된다. 엔진이 꺼져 있던 동안 지난 일정은 켜질 때 한 번만 보낸다(tests/test_cron.py).

## 엔진 사건 지켜보기 (watch·훅)

엔진이 남기는 모든 사건(티켓·실행·모듈·엔진)에는 층 안에서 늘어나는 순번 `seq`가 붙는다. 사람은 붙어서 볼 수 있다:

```sh
taskforce watch . --on ticket.transition run      # 지금부터, 티켓 상태 변화와 실행 사건만 한 줄씩
taskforce watch . --since-seq 4512                # 끊겼던 곳(마지막으로 본 seq) 다음부터 이어 받기
```
설정으로 바깥 프로그램을 불러 줄 수도 있다 — `config.toml`의 `[[hooks]]`(`on = ["*"]`이면 모든 사건, 대상 요약 `ticket_info`·`run_info`·`module_info`·`engine_info`를 함께 싣는다).
모듈 중 Leader·AU는 `tf subscribe --since-seq N`으로 같은 것을 받는다(docs/ENGINE.md 5-1절, tests/test_watch.py).

## 보존과 백업 (OPERATIONS D12)

하트비트가 하루 한 번 정리한다 — 관찰 기록(`events.jsonl`)은 `events_keep`(90일) 지난 줄을 지우고, 첨부는 **참조하는 티켓이 모두 닫히고
`attach_keep`(30일)이 지난 것**만 지운다(실린 티켓·결과가 복사된 로그 모두 참조로 본다. 지운 첨부를 읽으면 "정리된 첨부" 오류).
`tickets.db`는 `backup_every`(1일)마다 `.taskforce/backups/`에 SQLite 온라인 백업으로 사본을 뜨고 `backup_keep`(7개)만 남긴다.
값은 `config.toml`에서 바꾸고, 지금 바로 돌리려면 `taskforce housekeep <project>`(tests/test_housekeep.py).

## 1단계에서 아직 안 한 것

- 연결부의 첨부 전달 — 안쪽·바깥 층 사이에 결과 텍스트만 넘기고 첨부는 넘기지 않는다(`bridge.py`)
- 샌드박스·네트워크 차단 — 다른 모듈 홈·DB 파일 보호는 "실수 방지" 수준의 약속(ENGINE.md 4·10절, OPERATIONS D8)
- 여러 기계에 나눠 돌리기, 사용량 제한(ENGINE.md 10절, T-0061)
- 사람 창구의 Discord 연동 — 지금은 CLI + 로컬 대시보드(OPERATIONS D10, ENGINE.md 7절)
- SDK의 codex·grok 어댑터 — 지금은 headless claude 러너만(OPERATIONS D7)
